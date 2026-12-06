//! `ot-encoder-bench`: the measurement binary of `ot-encoder` (plan section 3.3).
//!
//! The coordinator runs it in the E- and P-legs (plan section 5.3). RF-E1 adds `export` and
//! `reference` (CPU only); RF-E2 adds `stages` and `run` on the device path (`--backend cuda`
//! needs the `kernels` feature and a GPU other than GPU 0; the host emulation needs neither).

#![forbid(unsafe_code)]

mod device;
mod ids;

use std::path::{Path, PathBuf};
use std::process::ExitCode;

use clap::{Parser, Subcommand, ValueEnum};
use ot_encoder::EncoderBackend;
use ot_encoder::device::Launch;
use ot_encoder::export::{ExportError, ExportOptions, export_encoder};
use ot_encoder::manifest::WeightDtype;
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::weights::TensorSource;

/// Measurement legs of the native encoder runtime
#[derive(Debug, Parser)]
#[command(name = "ot-encoder-bench", version, about)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Export a Hugging Face BERT-family snapshot to the native layout and manifest (CPU only)
    Export {
        /// Snapshot directory: config.json, the safetensors weights and, for a
        /// sentence-transformers model, modules.json and its module folders
        #[arg(long)]
        snapshot: PathBuf,
        /// Output directory for manifest.json and weights.safetensors
        #[arg(long)]
        out: PathBuf,
        /// Storage type: f16 for serving, f32 for the oracle mode
        #[arg(long, value_enum, default_value_t = Dtype::F16)]
        dtype: Dtype,
        /// SPDX licence id of the weights, e.g. Apache-2.0
        #[arg(long)]
        license: String,
        /// Hub repository; read from a Hub cache path when omitted
        #[arg(long)]
        repository: Option<String>,
        /// Hub revision; read from a Hub cache path when omitted
        #[arg(long)]
        revision: Option<String>,
    },
    /// Run the FP32 host reference over token ids and print the head's output as JSON
    Reference {
        /// An exported model directory (manifest.json), or a Hugging Face snapshot, which is
        /// exported in memory at FP32
        #[arg(long)]
        model: PathBuf,
        /// JSON file: {"ids": [[...], ...], "type_ids"?: [[...]], "lengths"?: [...]}; without
        /// lengths the rows are unpadded and padded here with the model's pad id
        #[arg(long)]
        ids: PathBuf,
        /// Write the JSON here instead of stdout
        #[arg(long)]
        out: Option<PathBuf>,
    },
    /// One batch eagerly on a backend, every stage and the head against the FP32 host
    /// reference (and the Python oracle's outputs.safetensors when given), as JSON
    Stages {
        /// An exported model directory or a Hugging Face snapshot
        #[arg(long)]
        model: PathBuf,
        /// Token ids, as for `reference` (the oracle's inputs.json)
        #[arg(long)]
        ids: PathBuf,
        /// The Python oracle's outputs.safetensors (scripts/encoder_oracle/real_refs.py)
        #[arg(long)]
        oracle: Option<PathBuf>,
        /// Which implementation of the device pass runs
        #[arg(long, value_enum, default_value_t = device::Backend::Cuda)]
        backend: device::Backend,
        /// Visible CUDA ordinal (set CUDA_VISIBLE_DEVICES to an allowed card, never GPU 0)
        #[arg(long, default_value_t = 0)]
        gpu: usize,
        /// Write the JSON here instead of stdout
        #[arg(long)]
        out: Option<PathBuf>,
    },
    /// A batch through a backend `repeat` times: its output and the milliseconds of each run
    Run {
        /// An exported model directory or a Hugging Face snapshot
        #[arg(long)]
        model: PathBuf,
        /// Token ids, as for `reference`
        #[arg(long)]
        ids: PathBuf,
        /// Which implementation runs
        #[arg(long, value_enum, default_value_t = device::Backend::Cuda)]
        backend: device::Backend,
        /// Visible CUDA ordinal
        #[arg(long, default_value_t = 0)]
        gpu: usize,
        /// Replay a CUDA graph per pass shape, or queue every launch
        #[arg(long, value_enum, default_value_t = LaunchArg::Graphs)]
        launch: LaunchArg,
        /// Runs
        #[arg(long, default_value_t = 1)]
        repeat: usize,
        /// Write the JSON here instead of stdout
        #[arg(long)]
        out: Option<PathBuf>,
    },
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum LaunchArg {
    Graphs,
    Eager,
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum Dtype {
    F16,
    F32,
}

impl From<Dtype> for WeightDtype {
    fn from(d: Dtype) -> Self {
        match d {
            Dtype::F16 => Self::F16,
            Dtype::F32 => Self::F32,
        }
    }
}

/// A failed subcommand.
#[derive(Debug, thiserror::Error)]
enum BenchError {
    #[error(transparent)]
    Export(#[from] ExportError),
    #[error(transparent)]
    Weights(#[from] ot_encoder::weights::WeightsError),
    #[error(transparent)]
    Encoder(#[from] ot_encoder::EncoderError),
    #[error("{path}: {message}")]
    Input { path: PathBuf, message: String },
    #[error("compare: {0}")]
    Compare(String),
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    let result = match cli.command {
        Command::Export {
            snapshot,
            out,
            dtype,
            license,
            repository,
            revision,
        } => export(
            &snapshot,
            &out,
            ExportOptions {
                dtype: dtype.into(),
                repository,
                revision,
                license,
            },
        ),
        Command::Reference { model, ids, out } => reference(&model, &ids, out.as_deref()),
        Command::Stages {
            model,
            ids,
            oracle,
            backend,
            gpu,
            out,
        } => device::stages(&device::StageArgs {
            model: &model,
            ids: &ids,
            oracle: oracle.as_deref(),
            backend,
            gpu,
        })
        .and_then(|json| write_json(&json, out.as_deref())),
        Command::Run {
            model,
            ids,
            backend,
            gpu,
            launch,
            repeat,
            out,
        } => device::run(&device::RunArgs {
            model: &model,
            ids: &ids,
            backend,
            gpu,
            launch: match launch {
                LaunchArg::Graphs => Launch::Graphs,
                LaunchArg::Eager => Launch::Eager,
            },
            repeat,
        })
        .and_then(|json| write_json(&json, out.as_deref())),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("ot-encoder-bench: {e}");
            ExitCode::FAILURE
        }
    }
}

fn export(snapshot: &Path, out: &Path, options: ExportOptions) -> Result<(), BenchError> {
    let exported = export_encoder(snapshot, &options)?;
    exported.write(out)?;
    let m = exported.manifest();
    eprintln!(
        "exported {:?} ({} layers, {} wide, {} tensors) to {}",
        m.family,
        m.dims.num_layers,
        m.dims.hidden_size,
        m.tensors.len(),
        out.display()
    );
    Ok(())
}

fn reference(model: &Path, ids: &Path, out: Option<&Path>) -> Result<(), BenchError> {
    let host = HostEncoder::new(device::source(model, WeightDtype::F32)?.as_ref())?;
    let batch = ids::read_batch(ids, host.manifest().dims.pad_token_id)?;
    let output = host.run(&batch)?;
    write_json(&ids::output_json(&output, batch.rows()), out)
}

/// `json` to `out`, or stdout.
fn write_json(json: &serde_json::Value, out: Option<&Path>) -> Result<(), BenchError> {
    let text = format!("{json}\n");
    match out {
        Some(path) => std::fs::write(path, text).map_err(|e| BenchError::Input {
            path: path.to_path_buf(),
            message: e.to_string(),
        }),
        None => {
            print!("{text}");
            Ok(())
        }
    }
}
