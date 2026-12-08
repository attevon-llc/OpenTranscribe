//! `ot-whisper-bench`: the measurement binary of `ot-whisper` (WN plan section 3.4).
//!
//! The coordinator runs it in kernel and pipeline legs. Legs are added as subcommands by the
//! lanes that own them. `kernels`, `mel` and `transcribe --device cuda` need a GPU (never one in
//! `OT_FORBIDDEN_GPUS`); `determinism` and `transcribe --device host` run the decode lane on the
//! FP32 host reference, practical on the synthetic model (or a few windows of a real one) only.

#![forbid(unsafe_code)]

mod determinism;
mod determinism_cuda;
mod gpu;
mod kernels;
mod lane_run;
mod mel;
mod products;
mod transcribe;

use std::num::NonZeroUsize;
use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand, ValueEnum};
use ot_whisper::export::{ExportError, ExportOptions, export_whisper};
use ot_whisper::manifest::WeightDtype;
use ot_whisper::mel::PadMode;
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
        /// Storage type: f16 for serving, f32 for the oracle mode, i8 for the W8A8 encoder
        /// (quantization plan section 5.2)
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
    /// Kernel parity on the device (P1): every kernel case against its oracle and tolerance, as
    /// one report; exits 1 when a case is outside its tolerance. Build with `--features kernels`
    /// (GPU: set CUDA_DEVICE_ORDER=PCI_BUS_ID and CUDA_VISIBLE_DEVICES to an allowed card, never 0)
    Kernels {
        /// Run every case of every kernel area (the one selection the leg makes)
        #[arg(long, required = true)]
        all: bool,
        /// The tolerance file
        #[arg(long, default_value = kernels::COMMITTED_TOLERANCES)]
        tolerances: PathBuf,
        /// Where to write the report (`ot-wn-kernel-leg/v1`)
        #[arg(long)]
        report: PathBuf,
    },
    /// Decode a window set through the decode lane at several group counts and refill orders and
    /// report how many windows keep their results (WN plan section 3.2). `--device host` takes an
    /// O-real-T oracle and compares tokens; `--device cuda` takes a recording's window dump and
    /// compares tokens, scores and alignments bit for bit, also with the features computed on the
    /// host as when the PCM arena is full (GPU: set CUDA_DEVICE_ORDER=PCI_BUS_ID and
    /// CUDA_VISIBLE_DEVICES to an allowed card, never 0)
    Determinism(DeterminismCli),
    /// What batch invariance costs per product: every Whisper product at the rows a lane presents
    /// it with, the key's one algorithm against the best algorithm for that row count (GPU: set
    /// CUDA_DEVICE_ORDER=PCI_BUS_ID and CUDA_VISIBLE_DEVICES to an allowed card, never 0)
    Products {
        /// Exported model directory (export-whisper output)
        #[arg(long)]
        model: PathBuf,
        /// Models volume of the persisted algorithms; the products are tuned by timing and the
        /// file written there
        #[arg(long)]
        tune_dir: Option<PathBuf>,
        /// Candidates the per-row-count best is searched among
        #[arg(long, default_value_t = 16)]
        candidates: usize,
        /// Where to write products.json
        #[arg(long)]
        report: PathBuf,
    },
    /// Decode whole recordings on the faster-whisper oracle's windows and prompt and write
    /// `ot-parity-hyp/v1` hypotheses (WN plan section 3.4, pipeline leg)
    Transcribe(TranscribeCli),
    /// Device log-mel of windows of a raw s16 file, against the f64 host reference (GPU: set
    /// CUDA_DEVICE_ORDER=PCI_BUS_ID and CUDA_VISIBLE_DEVICES to an allowed card, never 0)
    Mel {
        /// Raw little-endian s16 PCM at 16 kHz
        #[arg(long)]
        pcm: PathBuf,
        /// A window as START:SAMPLES, at most 480000 samples; repeat for a batch
        #[arg(long = "window", required = true, value_parser = mel::parse_window)]
        windows: Vec<(u64, usize)>,
        /// Mel bins: 80, or 128 for large-v3 and turbo
        #[arg(long, default_value_t = 128)]
        n_mels: usize,
        /// Padding: features-zero is faster-whisper's pipeline, audio-zero is transformers'
        #[arg(long, value_enum, default_value_t = Padding::FeaturesZero)]
        padding: Padding,
        /// Write the FP16 features here, `[windows][n_mels][3000]` little-endian bits
        #[arg(long)]
        out: Option<PathBuf>,
    },
}

/// The arguments of `determinism`.
#[derive(Debug, clap::Args)]
struct DeterminismCli {
    /// Exported model directory (export-whisper output)
    #[arg(long)]
    model: PathBuf,
    /// host: the O-real-T directory (reference.json and reference.safetensors)
    #[arg(long)]
    oracle: Option<PathBuf>,
    /// cuda: the oracle's `windows/` directory, one dump per recording
    #[arg(long)]
    windows: Option<PathBuf>,
    /// cuda: the recording to decode
    #[arg(long)]
    recording: Option<String>,
    /// host: the FP32 host reference; cuda: the CUDA lane
    #[arg(long, value_enum, default_value_t = LaneDevice::Host)]
    device: LaneDevice,
    /// Group counts, comma separated; the first is the reference run
    #[arg(long, value_delimiter = ',', default_value = "1,8")]
    groups: Vec<usize>,
    /// Beam widths, comma separated (1 is greedy)
    #[arg(long, value_delimiter = ',', default_value = "1,5")]
    beam: Vec<usize>,
    /// New-token limit per window (host only)
    #[arg(long)]
    max_new_tokens: Option<u32>,
    /// Decode only the first N windows
    #[arg(long)]
    limit: Option<usize>,
    /// Decode steps per check
    #[arg(long, default_value_t = 8)]
    steps_per_check: usize,
    /// Where to write determinism.json
    #[arg(long)]
    report: PathBuf,
}

/// The arguments of `transcribe`.
#[derive(Debug, clap::Args)]
struct TranscribeCli {
    /// Exported model directory (export-whisper output)
    #[arg(long)]
    model: PathBuf,
    /// The oracle's window dumps: `<hyp out>/windows`, one `<recording>/windows.json` each
    #[arg(long)]
    windows: PathBuf,
    /// The model's Hugging Face `tokenizer.json`
    #[arg(long)]
    tokenizer: PathBuf,
    /// Recording ids to decode, comma separated (default: every dump)
    #[arg(long, value_delimiter = ',')]
    recordings: Vec<String>,
    /// Beam width (1 is greedy)
    #[arg(long, default_value_t = 5, value_parser = clap::value_parser!(u32).range(1..=8))]
    beam: u32,
    /// Groups of the decode lane
    #[arg(long, default_value_t = 8)]
    groups: usize,
    /// Decode steps per check
    #[arg(long, default_value_t = 8)]
    steps_per_check: usize,
    /// Decode only the first N windows of each recording (a path check, not a measurement)
    #[arg(long)]
    limit_windows: Option<usize>,
    /// cuda: the lane on the GPU (set CUDA_DEVICE_ORDER=PCI_BUS_ID and CUDA_VISIBLE_DEVICES,
    /// never 0); cpu: the native CPU backend; host: the FP32 host reference
    #[arg(long, value_enum, default_value_t = TranscribeDevice::Cuda)]
    device: TranscribeDevice,
    /// cpu: threads of the CPU backend's pool
    #[arg(long, default_value_t = NonZeroUsize::MIN)]
    threads: NonZeroUsize,
    /// Log-mel on the device (the `wmel` kernels) instead of the f64 host reference; cuda only
    #[arg(long)]
    device_mel: bool,
    /// Read every window from the recording's PCM uploaded once to the device: log-mel and
    /// encoder input stay there, and no feature crosses PCIe (D16); cuda only
    #[arg(long)]
    device_pcm: bool,
    /// Models volume of the persisted GEMM algorithms: `<dir>/engine/tune/<device>-<cuBLASLt
    /// version>-<model>.json` is used when its key matches and written after the run (WN-9)
    #[arg(long)]
    tune_dir: Option<PathBuf>,
    /// With --tune-dir: time the candidates of a product the file lacks instead of taking
    /// cuBLASLt's first
    #[arg(long, requires = "tune_dir")]
    tune: bool,
    /// Output directory: `<system>/<recording>.json`, `timing.<system>.json`,
    /// `tokens.<system>.json`
    #[arg(long)]
    out: PathBuf,
}

impl TranscribeCli {
    fn into_args(self) -> transcribe::Args {
        transcribe::Args {
            model: self.model,
            windows: self.windows,
            tokenizer: self.tokenizer,
            recordings: self.recordings,
            beam: self.beam as usize,
            groups: self.groups,
            steps_per_check: self.steps_per_check,
            limit_windows: self.limit_windows,
            device: match self.device {
                TranscribeDevice::Cuda => transcribe::Device::Cuda,
                TranscribeDevice::Cpu => transcribe::Device::Cpu {
                    threads: self.threads,
                },
                TranscribeDevice::Host => transcribe::Device::Host,
            },
            device_mel: self.device_mel,
            device_pcm: self.device_pcm,
            tune_dir: self.tune_dir,
            tune: self.tune,
            out: self.out,
        }
    }
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum LaneDevice {
    Cuda,
    Host,
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum TranscribeDevice {
    Cuda,
    Cpu,
    Host,
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum Padding {
    FeaturesZero,
    AudioZero,
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum Dtype {
    F16,
    F32,
    I8,
}

#[derive(Debug, thiserror::Error)]
enum BenchError {
    #[error(transparent)]
    Parity(#[from] ParityError),
    #[error(transparent)]
    Export(#[from] ExportError),
    #[error(transparent)]
    Determinism(#[from] determinism::DeterminismError),
    #[error("{0}: {1}")]
    Write(PathBuf, String),
    #[error(transparent)]
    Mel(#[from] mel::MelBenchError),
    #[error(transparent)]
    Transcribe(#[from] transcribe::TranscribeError),
    #[error(transparent)]
    Kernels(#[from] kernels::KernelsError),
    #[error(transparent)]
    Products(#[from] products::ProductsError),
    #[error("{0} kernel cases are outside their tolerance; see the report")]
    KernelsFailed(usize),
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
                    Dtype::I8 => WeightDtype::I8,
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
        Command::Determinism(cli) => run_determinism(cli)?,
        Command::Kernels {
            all: _,
            tolerances,
            report,
        } => run_kernels(&tolerances, &report)?,
        Command::Products {
            model,
            tune_dir,
            candidates,
            report,
        } => run_products(
            &products::Args {
                model,
                tune_dir,
                candidates,
            },
            &report,
        )?,
        Command::Transcribe(cli) => {
            let args = cli.into_args();
            let system = transcribe::run(&args)?;
            println!("{}", args.out.join(system).display());
        }
        Command::Mel {
            pcm,
            windows,
            n_mels,
            padding,
            out,
        } => mel::run(&mel::MelArgs {
            pcm,
            windows,
            n_mels,
            mode: match padding {
                Padding::FeaturesZero => PadMode::FeaturesZero,
                Padding::AudioZero => PadMode::AudioZero,
            },
            out,
        })?,
    }
    Ok(())
}

/// The determinism leg: writes the report and prints the lowest identical share.
fn run_determinism(cli: DeterminismCli) -> Result<(), BenchError> {
    let report = cli.report;
    let doc = match cli.device {
        LaneDevice::Host => determinism::run(&determinism::Args {
            model: cli.model,
            oracle: cli.oracle.ok_or(determinism::DeterminismError::Usage(
                "--device host needs --oracle",
            ))?,
            groups: cli.groups,
            beams: cli.beam,
            max_new_tokens: cli.max_new_tokens,
            limit: cli.limit,
            steps_per_check: cli.steps_per_check,
        })?,
        LaneDevice::Cuda => determinism_cuda::run(&determinism_cuda::Args {
            model: cli.model,
            windows: cli.windows.ok_or(determinism::DeterminismError::Usage(
                "--device cuda needs --windows and --recording",
            ))?,
            recording: cli.recording.ok_or(determinism::DeterminismError::Usage(
                "--device cuda needs --windows and --recording",
            ))?,
            groups: cli.groups,
            beams: cli.beam,
            limit: cli.limit,
            steps_per_check: cli.steps_per_check,
        })?,
    };
    write_json(&report, &doc)?;
    let worst = doc.rows.iter().map(|r| r.share).fold(1.0, f64::min);
    println!(
        "{} runs over {} windows on {}; lowest identical share {worst:.4} -> {}",
        doc.rows.len(),
        doc.windows,
        doc.device,
        report.display()
    );
    Ok(())
}

/// The cost leg: prints each pass's ratio and writes the per-product table.
fn run_products(args: &products::Args, report: &std::path::Path) -> Result<(), BenchError> {
    let doc = products::run(args)?;
    write_json(report, &doc)?;
    for t in &doc.totals {
        println!(
            "{} at {}: {:.3} ms invariant, {:.3} ms per-row best, ratio {:.4}",
            t.pass, t.scenario, t.invariant_ms, t.best_ms, t.ratio
        );
    }
    println!("{} products -> {}", doc.rows.len(), report.display());
    Ok(())
}

/// The kernel leg: the report is written whatever the verdicts, then a failed case fails the run.
fn run_kernels(tolerances: &std::path::Path, report: &std::path::Path) -> Result<(), BenchError> {
    let doc = kernels::run(tolerances)?;
    write_json(report, &doc)?;
    println!(
        "{} kernel cases, {} failed -> {}",
        doc.rows.len(),
        doc.failed,
        report.display()
    );
    if doc.failed > 0 {
        return Err(BenchError::KernelsFailed(doc.failed));
    }
    Ok(())
}

/// Writes `value` as pretty JSON with a final newline.
fn write_json(path: &std::path::Path, value: &impl serde::Serialize) -> Result<(), BenchError> {
    let text = serde_json::to_string_pretty(value)
        .map_err(|e| BenchError::Write(path.to_owned(), e.to_string()))?;
    std::fs::write(path, text + "\n").map_err(|e| BenchError::Write(path.to_owned(), e.to_string()))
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
