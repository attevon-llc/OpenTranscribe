//! `ot-encoder-bench`: the measurement binary of `ot-encoder` (plan section 3.3).
//!
//! The coordinator runs it in the E- and P-legs (plan section 5.3); lanes never run it on a GPU.
//! RF-E1 adds `export` (CPU only); RF-E2 adds `stages`, `run` and `sweep` on the device path.

#![forbid(unsafe_code)]

use std::path::{Path, PathBuf};
use std::process::ExitCode;

use clap::{Parser, Subcommand, ValueEnum};
use ot_encoder::export::{ExportError, ExportOptions, export_encoder};
use ot_encoder::manifest::WeightDtype;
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
