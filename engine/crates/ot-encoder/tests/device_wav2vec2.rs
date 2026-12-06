//! The wav2vec2 device path against the FP32 host reference and `transformers` on the three
//! baseline-3 clips of `scripts/encoder_oracle/wav2vec2_refs.py real` (plan section 3.1 row 6:
//! per-clip |Δp| ≤ 2e-3, identical label). Needs a GPU of sm_80 or newer, the built `nn` kernel
//! artifacts with the `kernels` feature (without them the load fails with cudakit's typed
//! `AreaTierNotCompiledIn`), and the oracle outside git, so it is ignored by default; it compiles
//! in every build so the default lint leg checks it. An E-n / P-n leg runs it:
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
//! OT_ENCODER_W2V_DIR=/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/encoder-real/gender \
//!     cargo test --locked -p ot-encoder --features kernels --test device_wav2vec2 -- --ignored --nocapture
//! ```

use std::path::PathBuf;

use ot_encoder::audio::AudioBatch;
use ot_encoder::export::{ExportOptions, export_encoder};
use ot_encoder::families::wav2vec2::DeviceWav2vec2;
use ot_encoder::manifest::WeightDtype;
use ot_encoder::reference::wav2vec2::HostWav2vec2;
use ot_encoder::{AudioBackend, Output};
use ot_nn::kernels::NnRuntime;
use ot_whisper::parity::compare_f32;
use ot_whisper::st::MappedSafetensors;
use serde::Deserialize;

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// Per-clip probability (plan section 3.1 row 6).
const PROB_ABS: f64 = 2e-3;

#[derive(Debug, Deserialize)]
struct RealInputs {
    snapshot: PathBuf,
    clips: Vec<serde_json::Value>,
}

fn scores(output: &Output) -> TestResult<(&[f32], &[f32])> {
    match output {
        Output::Scores { logits, scores, .. } => Ok((logits, scores)),
        Output::Embeddings { .. } | Output::Tokens { .. } => Err("not a classifier".into()),
    }
}

#[test]
#[ignore = "needs a GPU, --features kernels and OT_ENCODER_W2V_DIR (wav2vec2_refs.py real)"]
fn device_gender_model_matches_the_host_reference_and_pytorch() -> TestResult {
    let dir =
        PathBuf::from(std::env::var_os("OT_ENCODER_W2V_DIR").ok_or("set OT_ENCODER_W2V_DIR")?);
    let inputs: RealInputs =
        serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json"))?)?;
    let oracle = MappedSafetensors::open(&dir.join("activations.safetensors"))?;
    let clips = (0..inputs.clips.len())
        .map(|i| Ok(oracle.f32(&format!("c{i}.samples"))?.1))
        .collect::<TestResult<Vec<_>>>()?;
    let refs: Vec<&[f32]> = clips.iter().map(Vec::as_slice).collect();
    let batch = AudioBatch::new(&refs);

    // The production export (FP16), and the reference on the same rounded weights.
    let options = ExportOptions {
        dtype: WeightDtype::F16,
        repository: None,
        revision: None,
        license: "Apache-2.0".into(),
    };
    let exported = export_encoder(&inputs.snapshot, &options)?;
    let runtime = NnRuntime::open(0, cudakit::Options::default())?;
    let started = std::time::Instant::now();
    let device = DeviceWav2vec2::new(runtime, &exported)?;
    eprintln!("load {:.3} s", started.elapsed().as_secs_f64());
    let started = std::time::Instant::now();
    let on_device = device.run(&batch)?;
    eprintln!(
        "device: {} clips in {:.3} s (first run, plans built)",
        batch.rows(),
        started.elapsed().as_secs_f64()
    );
    let started = std::time::Instant::now();
    device.run(&batch)?;
    eprintln!("device: warm {:.3} s", started.elapsed().as_secs_f64());
    let host = HostWav2vec2::new(&exported)?.run(&batch)?;

    let (dev_logits, dev_scores) = scores(&on_device)?;
    let (host_logits, host_scores) = scores(&host)?;
    let vs_host = compare_f32(dev_scores, host_scores)?;
    let logits_vs_host = compare_f32(dev_logits, host_logits)?;
    eprintln!(
        "device vs host (FP16 weights): max |Δp| {:.3e}, logits rel_l2 {:.3e}",
        vs_host.max_abs, logits_vs_host.rel_l2
    );
    for (i, (d, h)) in dev_scores
        .chunks_exact(2)
        .zip(host_scores.chunks_exact(2))
        .enumerate()
    {
        let want = oracle.f32(&format!("c{i}.scores"))?.1;
        let vs_torch = compare_f32(d, &want)?;
        eprintln!(
            "clip {i}: device p = {d:?}, host p = {h:?}, torch p = {want:?}, |Δp| vs torch {:.3e}",
            vs_torch.max_abs
        );
        assert!(
            vs_torch.max_abs <= PROB_ABS,
            "clip {i}: {}",
            vs_torch.max_abs
        );
        assert_eq!(d[1] > d[0], want[1] > want[0], "clip {i}: label differs");
    }
    assert!(
        vs_host.max_abs <= PROB_ABS,
        "device vs host {}",
        vs_host.max_abs
    );
    Ok(())
}
