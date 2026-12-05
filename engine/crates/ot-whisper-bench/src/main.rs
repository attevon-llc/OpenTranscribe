//! `ot-whisper-bench`: the measurement binary of `ot-whisper` (WN plan section 3.4).
//!
//! The coordinator runs it in kernel and pipeline legs; lanes never run it on a GPU. Legs are
//! added as subcommands by the lanes that own them. The subcommands here need no GPU.

#![forbid(unsafe_code)]

use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand, ValueEnum};
use ot_whisper::export::{ExportError, ExportOptions, export_whisper};
use ot_whisper::manifest::WeightDtype;
use ot_whisper::parity::{ParityError, ToleranceFile};

/// Measurement legs of the native Whisper runtime
#[derive(Debug, Parser)]
#[command(name = "ot-whisper-bench", version, about)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Validate a kernel tolerance file: classes, kernel entries and reasons for loosening
    Tolerances {
        /// Path of `kernel_tolerances.toml`
        file: PathBuf,
    },
    /// Export a Hugging Face Whisper snapshot to the native layout and manifest (CPU only)
    ExportWhisper {
        /// Snapshot directory: config.json, generation_config.json, tokenizer.json and the
        /// safetensors weights (one file or an index of shards)
        #[arg(long)]
        model_dir: PathBuf,
        /// Output directory for manifest.json and weights.safetensors
        #[arg(long)]
        out: PathBuf,
        /// Storage type: f16 for serving, f32 for the oracle mode
        #[arg(long, value_enum, default_value_t = Dtype::F16)]
        dtype: Dtype,
        /// SPDX licence id of the weights, e.g. MIT for openai/whisper-*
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

#[derive(Debug, thiserror::Error)]
enum BenchError {
    #[error(transparent)]
    Parity(#[from] ParityError),
    #[error(transparent)]
    Export(#[from] ExportError),
}

fn run(cli: Cli) -> Result<(), BenchError> {
    match cli.command {
        Command::Tolerances { file } => {
            let tolerances = ToleranceFile::load(&file)?;
            println!("ok; kernels: {}", tolerances.kernel_names().count());
        }
        Command::ExportWhisper {
            model_dir,
            out,
            dtype,
            license,
            repository,
            revision,
        } => {
            let options = ExportOptions {
                dtype: match dtype {
                    Dtype::F16 => WeightDtype::F16,
                    Dtype::F32 => WeightDtype::F32,
                },
                repository,
                revision,
                license,
            };
            let manifest = export_whisper(&model_dir, &out, &options)?;
            println!(
                "exported {} tensors ({}/{}) -> {}",
                manifest.tensors.len(),
                manifest.source.repository,
                manifest.source.revision,
                out.display()
            );
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    match run(Cli::parse()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("error: {error}");
            ExitCode::from(1)
        }
    }
}
