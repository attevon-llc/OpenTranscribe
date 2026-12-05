//! S4 / S4b: does speakrs embed into the same space as the v4 sidecar, and which math mode and
//! window rule keep stored voiceprints comparable?
//!
//! Modes (`--mode`):
//!
//! * `gen-windows` (no GPU): build the committed window list `ot-embed-windows/v1` from the
//!   reference RTTMs of a manifest (default 134 windows, see `spike_diar::windows`).
//! * `s4`: embed every window with speakrs in FP32 and TF32 using the v4 tiling rule, write one
//!   `ot-embed-vectors/v1` file per math mode and, with `--reference` (the output of
//!   `tools/engine-spikes/py/embed_reference.py`), the cosine summary (min, p1, p50, mean) per
//!   mode, plus FP32 against TF32. Records the embedding dimension and the SHA-256 of every
//!   model file (checkpoint identity).
//! * `s4b`: (a) each window tiled to 10 s against embedded at native length, split by window
//!   length; (b) with `--corpus-file`, for every speaker of every recording, the vector the
//!   migration rule builds from the speaker's diarized segments against speakrs' inline
//!   `speaker_centroids()` of the same diarization, with the mean pairwise cosine of the windows
//!   used (`intra_cosine`).
//!
//! The target card comes from `CUDA_VISIBLE_DEVICES` (one integer, not 0) with
//! `CUDA_DEVICE_ORDER=PCI_BUS_ID`.

mod s4;
mod s4b;
mod windows_io;

use std::path::{Path, PathBuf};
use std::process::ExitCode;

use clap::{Parser, ValueEnum};
use spike_common::manifest::Manifest;
use spike_common::result::write_atomic;
use spike_common::{Result, SpikeError, rttm};
use spike_diar::cli::{MathArg, ModeArg};
use spike_diar::windows::{self, RecordingTurns};

/// Which measurement to run.
#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum)]
pub enum Step {
    /// Build the window list from reference RTTMs.
    GenWindows,
    /// Drift against the v4 sidecar vectors, per math mode.
    S4,
    /// Window-rule studies: tile versus native, migrated versus inline centroid.
    S4b,
}

/// S4 / S4b: embedding drift and window-rule studies.
#[derive(Debug, Parser)]
#[command(version, about)]
pub struct Args {
    /// Measurement to run.
    #[arg(long, value_enum)]
    pub mode: Step,
    /// Directory the manifest and window paths are relative to.
    #[arg(long)]
    pub audio_dir: PathBuf,
    /// Window list: written by `gen-windows`, read by `s4` and `s4b`.
    #[arg(long)]
    pub windows: PathBuf,
    /// Output directory for `s4` and `s4b`.
    #[arg(long)]
    pub out_dir: Option<PathBuf>,
    /// Parity manifest with `reference_rttm`: needed by `gen-windows` and `s4b` part (b).
    #[arg(long)]
    pub corpus_file: Option<PathBuf>,
    /// v4 sidecar vectors from `py/embed_reference.py` (`s4`).
    #[arg(long)]
    pub reference: Option<PathBuf>,
    /// Windows to generate.
    #[arg(long, default_value_t = 134)]
    pub count: usize,
    /// speakrs CUDA mode.
    #[arg(long, value_enum, default_value_t = ModeArg::Cuda)]
    pub speakrs_mode: ModeArg,
    /// Embedding arithmetic for `s4b` (`s4` always runs both).
    #[arg(long, value_enum, default_value_t = MathArg::Tf32)]
    pub math: MathArg,
    /// Longest window embedded per segment in `s4b` part (b); 0 disables the cap.
    #[arg(long, default_value_t = 10.0)]
    pub max_window_s: f64,
    /// Local speakrs model directory; omit to download `avencera/speakrs-models`.
    #[arg(long)]
    pub models_dir: Option<PathBuf>,
}

fn main() -> ExitCode {
    let args = Args::parse();
    let outcome = match args.mode {
        Step::GenWindows => gen_windows(&args),
        Step::S4 => require_out_dir(&args).and_then(|dir| s4::run(&args, dir)),
        Step::S4b => require_out_dir(&args).and_then(|dir| s4b::run(&args, dir)),
    };
    match outcome {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("spike-embed-drift: {error}");
            ExitCode::FAILURE
        }
    }
}

fn require_out_dir(args: &Args) -> Result<&Path> {
    args.out_dir
        .as_deref()
        .ok_or_else(|| SpikeError::Invalid("--out-dir is required for s4 and s4b".into()))
}

fn gen_windows(args: &Args) -> Result<()> {
    let corpus = args
        .corpus_file
        .as_deref()
        .ok_or_else(|| SpikeError::Invalid("--corpus-file is required for gen-windows".into()))?;
    let manifest = Manifest::load(corpus)?;
    let mut parsed = Vec::new();
    for recording in &manifest.files {
        let path = recording.rttm_path(&args.audio_dir).ok_or_else(|| {
            SpikeError::Invalid(format!("{} has no reference_rttm", recording.recording_id))
        })?;
        let text = std::fs::read_to_string(&path).map_err(|source| SpikeError::Io {
            op: "read",
            path: path.clone(),
            source,
        })?;
        parsed.push((recording, rttm::parse(&text)?));
    }
    let recordings: Vec<RecordingTurns<'_>> = parsed
        .iter()
        .map(|(recording, turns)| RecordingTurns {
            recording_id: &recording.recording_id,
            wav: &recording.filename,
            turns,
        })
        .collect();
    let list = windows::build(&recordings, args.count);
    let text = serde_json::to_string_pretty(&list).map_err(|source| SpikeError::Json {
        context: "serialise window list".into(),
        source,
    })?;
    write_atomic(&args.windows, text.as_bytes())?;
    eprintln!(
        "wrote {} windows to {}",
        list.windows.len(),
        args.windows.display()
    );
    Ok(())
}
