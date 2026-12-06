//! `stages` and `run`: the device path against the FP32 host reference and the Python oracle
//! (plan section 5.3, the E-n and P-n legs).
//!
//! `stages` runs one batch eagerly on the chosen backend and the host reference, and reports
//! each stage's agreement at the valid tokens (`emb`, `layer<k>`) and the head's against the
//! reference and, given `outputs.safetensors`, against the Python oracle. `run` runs a batch
//! `repeat` times (graphs by default) and reports the output and the wall time per run.

use std::path::Path;
use std::time::Instant;

use clap::ValueEnum;
use ot_encoder::device::{CudaEncoder, EncoderDevice, Launch};
use ot_encoder::emulate::{EmulatedEncoder, Precision};
use ot_encoder::export::{ExportOptions, export_encoder};
use ot_encoder::manifest::{MANIFEST_FILE, WeightDtype};
use ot_encoder::parity::{HeadAgreement, compare_f32, compare_outputs, oracle_output};
use ot_encoder::reference::Stages;
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::runner::valid_tokens;
use ot_encoder::weights::{EncoderWeights, TensorSource};
use ot_encoder::{EncoderBackend, Output, TokenBatch};
use serde_json::{Value, json};

use crate::BenchError;

/// Which implementation of the device pass runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum)]
pub(crate) enum Backend {
    /// The CUDA backend (needs the `kernels` feature and a GPU).
    Cuda,
    /// The host emulation at FP16, the device's arithmetic.
    EmulateFp16,
    /// The host emulation without rounding: the FP32 oracle mode.
    EmulateFp32,
    /// The FP32 host reference itself.
    Host,
}

/// The model at `path` (an export or a Hugging Face snapshot exported in memory) at `dtype`.
pub(crate) fn source(path: &Path, dtype: WeightDtype) -> Result<Box<dyn TensorSource>, BenchError> {
    if path.join(MANIFEST_FILE).is_file() {
        return Ok(Box::new(EncoderWeights::open(path)?));
    }
    let options = ExportOptions {
        dtype,
        repository: Some(path.display().to_string()),
        revision: Some("local".into()),
        license: "NOASSERTION".into(),
    };
    Ok(Box::new(export_encoder(path, &options)?))
}

/// A backend over `src`; `Some` stage function for the backends that record stages.
fn backend(
    kind: Backend,
    src: &dyn TensorSource,
    gpu: usize,
    launch: Launch,
) -> Result<Box<dyn StageBackend>, BenchError> {
    Ok(match kind {
        Backend::Cuda => Box::new(CudaEncoder::new(EncoderDevice::open(gpu)?, src, launch)?),
        Backend::EmulateFp16 => Box::new(EmulatedEncoder::new(src, Precision::Fp16)?),
        Backend::EmulateFp32 => Box::new(EmulatedEncoder::new(src, Precision::Fp32)?),
        Backend::Host => Box::new(HostEncoder::new(src)?),
    })
}

/// A backend that can also report its stages.
trait StageBackend: EncoderBackend {
    fn stages(&self, batch: &TokenBatch) -> Result<(Stages, Output), ot_encoder::EncoderError>;
}

impl StageBackend for CudaEncoder {
    fn stages(&self, batch: &TokenBatch) -> Result<(Stages, Output), ot_encoder::EncoderError> {
        CudaEncoder::stages(self, batch)
    }
}

impl StageBackend for EmulatedEncoder {
    fn stages(&self, batch: &TokenBatch) -> Result<(Stages, Output), ot_encoder::EncoderError> {
        EmulatedEncoder::stages(self, batch)
    }
}

impl StageBackend for HostEncoder {
    fn stages(&self, batch: &TokenBatch) -> Result<(Stages, Output), ot_encoder::EncoderError> {
        reference_stages(self, batch)
    }
}

/// The reference's stages at the valid tokens, and its output.
fn reference_stages(
    host: &HostEncoder,
    batch: &TokenBatch,
) -> Result<(Stages, Output), ot_encoder::EncoderError> {
    let mut raw = Stages::new();
    let output = host.run_with_stages(batch, Some(&mut raw))?;
    let d = host.manifest().dims.hidden_size;
    let stages = raw
        .into_iter()
        .map(|(k, v)| (k, valid_tokens(&v, batch.seq(), batch.lengths(), d)))
        .collect();
    Ok((stages, output))
}

fn head_json(a: &HeadAgreement) -> Value {
    json!({
        "logits_max_abs": a.logits_abs,
        "scores_max_abs": a.scores_abs,
        "min_cosine": a.min_cosine,
        "rel_l2": a.rel_l2,
    })
}

/// Options of a `stages` run.
pub(crate) struct StageArgs<'a> {
    pub(crate) model: &'a Path,
    pub(crate) ids: &'a Path,
    pub(crate) oracle: Option<&'a Path>,
    pub(crate) backend: Backend,
    pub(crate) gpu: usize,
}

/// The `stages` report.
pub(crate) fn stages(args: &StageArgs<'_>) -> Result<Value, BenchError> {
    let reference = HostEncoder::new(source(args.model, WeightDtype::F32)?.as_ref())?;
    let device_src = source(args.model, WeightDtype::F16)?;
    let device = backend(args.backend, device_src.as_ref(), args.gpu, Launch::Eager)?;
    let batch = crate::ids::read_batch(args.ids, reference.manifest().dims.pad_token_id)?;
    let (want, want_out) = reference_stages(&reference, &batch)?;
    let (got, got_out) = device.stages(&batch)?;
    let mut rows = Vec::new();
    for (name, values) in &want {
        let Some(ours) = got.get(name) else {
            rows.push(json!({ "stage": name, "missing": true }));
            continue;
        };
        let a = compare_f32(ours, values).map_err(|e| BenchError::Compare(e.to_string()))?;
        eprintln!(
            "{name:>10}: rel_l2 {:.3e} max_abs {:.3e} ({} values)",
            a.rel_l2, a.max_abs, a.n
        );
        rows.push(json!({ "stage": name, "rel_l2": a.rel_l2, "max_abs": a.max_abs, "n": a.n }));
    }
    let vs_host =
        compare_outputs(&got_out, &want_out).map_err(|e| BenchError::Compare(e.to_string()))?;
    eprintln!("head vs host reference: {vs_host:?}");
    let vs_oracle = match args.oracle {
        Some(path) => {
            let oracle =
                oracle_output(path, &got_out, batch.lengths()).map_err(BenchError::Compare)?;
            let a = compare_outputs(&got_out, &oracle)
                .map_err(|e| BenchError::Compare(e.to_string()))?;
            eprintln!("head vs Python oracle: {a:?}");
            Some(head_json(&a))
        }
        None => None,
    };
    Ok(json!({
        "backend": format!("{:?}", args.backend),
        "rows": batch.rows(),
        "lengths": batch.lengths(),
        "stages": rows,
        "head_vs_host": head_json(&vs_host),
        "head_vs_oracle": vs_oracle,
        "output": crate::ids::output_json(&got_out, batch.rows()),
    }))
}

/// Options of a `run`.
pub(crate) struct RunArgs<'a> {
    pub(crate) model: &'a Path,
    pub(crate) ids: &'a Path,
    pub(crate) backend: Backend,
    pub(crate) gpu: usize,
    pub(crate) launch: Launch,
    pub(crate) repeat: usize,
}

/// The `run` report: the output and the wall time of each run.
pub(crate) fn run(args: &RunArgs<'_>) -> Result<Value, BenchError> {
    let dtype = if args.backend == Backend::Host {
        WeightDtype::F32
    } else {
        WeightDtype::F16
    };
    let src = source(args.model, dtype)?;
    let model = backend(args.backend, src.as_ref(), args.gpu, args.launch)?;
    let batch = crate::ids::read_batch(args.ids, model.manifest().dims.pad_token_id)?;
    let mut times = Vec::new();
    let mut output = None;
    for _ in 0..args.repeat.max(1) {
        let start = Instant::now();
        output = Some(model.run(&batch)?);
        times.push(start.elapsed().as_secs_f64() * 1e3);
    }
    let output = output.ok_or_else(|| BenchError::Compare("no run".into()))?;
    eprintln!("ms per run: {times:.3?}");
    Ok(json!({
        "backend": format!("{:?}", args.backend),
        "launch": format!("{:?}", args.launch),
        "rows": batch.rows(),
        "ms": times,
        "output": crate::ids::output_json(&output, batch.rows()),
    }))
}
