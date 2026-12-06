//! `ot-whisper-bench transcribe` (WN plan sections 3.4 and 5.6): whole recordings through the
//! decode lane, on the windows and prompt the faster-whisper oracle decoded, written as
//! `ot-parity-hyp/v1` hypotheses for `scripts/score_asr_parity.py`.
//!
//! Input is the oracle's window dump ([`dump`]); the bench builds no prompt and no window plan.
//! Features are the f64 host log-mel in faster-whisper's padding mode. Text is the `tokenizers`
//! crate's decode of the text tokens (ids below `<|endoftext|>`, as faster-whisper's
//! `Tokenizer.decode`), split on whitespace into words.
//!
//! Word times are the window's span until LN-C4's DTW lands: every word of a window starts at the
//! window's first sample and ends at its last, and `system_meta.word_times` says `window`, so a
//! timing row of these files measures windows, not words.
//!
//! Output, beside faster-whisper's own (`oracle_real_faster_whisper.py hyp`):
//! `<out>/<system>/<recording>.json` (the hypotheses), `<out>/timing.<system>.json` and
//! `<out>/tokens.<system>.json` (each window's tokens, for a token comparison with the oracle's).

pub mod dump;
mod output;

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Instant;

use ot_whisper::lane::host::EncodeMemo;
use ot_whisper::parity::{Hypothesis, HypothesisWord};
use ot_whisper::reference::model::HostModel;
use ot_whisper::weights::ModelWeights;

use crate::lane_run::{HOST_DEVICE, LaneRun, batched_search};
pub use output::{FileTiming, write_side_files};

/// The device the lane runs on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Device {
    /// The CUDA lane device (not built yet: [`TranscribeError::DeviceUnavailable`]).
    Cuda,
    /// The FP32 host reference: exact, and hours per recording on a real model.
    Host,
}

/// What `transcribe` was asked to do.
#[derive(Debug, Clone)]
pub struct Args {
    /// Exported model directory.
    pub model: PathBuf,
    /// The oracle's `windows/` directory: one dump directory per recording.
    pub windows: PathBuf,
    /// `tokenizer.json` of the model.
    pub tokenizer: PathBuf,
    /// Recordings to decode; every dump directory when empty.
    pub recordings: Vec<String>,
    /// Beam width (1 is greedy).
    pub beam: usize,
    /// Groups of the lane.
    pub groups: usize,
    /// Decode steps per check.
    pub steps_per_check: usize,
    /// Decode only the first N windows of each recording (a path check, not a measurement).
    pub limit_windows: Option<usize>,
    /// The device.
    pub device: Device,
    /// Output directory.
    pub out: PathBuf,
}

/// A failed `transcribe`.
#[derive(Debug, thiserror::Error)]
pub enum TranscribeError {
    /// The CUDA lane device does not exist yet.
    #[error(
        "the CUDA lane device is not built yet (WN plan 5.6 'decode Whisper greedily on a step \
         graph' and the CUDA LaneDevice of 5.7); `--device host` runs the FP32 host reference, \
         which takes hours per recording on a real model"
    )]
    DeviceUnavailable,
    /// An input could not be read.
    #[error("{0}: {1}")]
    Input(PathBuf, String),
    /// The window dump is not usable.
    #[error(transparent)]
    Dump(#[from] dump::DumpError),
    /// The lane failed.
    #[error(transparent)]
    Lane(#[from] ot_whisper::lane::LaneError),
    /// An output could not be written.
    #[error(transparent)]
    Output(#[from] ot_whisper::parity::ParityError),
}

fn input(path: &Path, e: impl std::fmt::Display) -> TranscribeError {
    TranscribeError::Input(path.to_path_buf(), e.to_string())
}

/// The system label of a run: engine, version, model directory name, beam and device.
#[must_use]
pub fn system_name(model: &Path, beam: usize, device: &str) -> String {
    let name = model
        .file_name()
        .map_or_else(|| "model".to_owned(), |n| n.to_string_lossy().into_owned());
    format!(
        "otw{}-{name}-beam{beam}-{device}",
        env!("CARGO_PKG_VERSION")
    )
}

/// Words of a window's text, each timed with the window's span.
#[must_use]
pub fn window_words(text: &str, (start, end): (f64, f64)) -> Vec<HypothesisWord> {
    text.split_whitespace()
        .map(|w| HypothesisWord {
            w: w.to_owned(),
            start,
            end,
            speaker: None,
            p: None,
        })
        .collect()
}

/// The recordings to decode: `wanted`, or every directory under `windows`, sorted.
fn recordings(windows: &Path, wanted: &[String]) -> Result<Vec<String>, TranscribeError> {
    if !wanted.is_empty() {
        return Ok(wanted.to_vec());
    }
    let mut found = Vec::new();
    for entry in std::fs::read_dir(windows).map_err(|e| input(windows, e))? {
        let entry = entry.map_err(|e| input(windows, e))?;
        if entry.path().join(dump::WINDOWS_FILE).is_file() {
            found.push(entry.file_name().to_string_lossy().into_owned());
        }
    }
    found.sort();
    if found.is_empty() {
        return Err(input(windows, "no <recording>/windows.json under it"));
    }
    Ok(found)
}

/// Runs `transcribe` and returns the system label it wrote.
///
/// # Errors
///
/// [`TranscribeError`]: the CUDA device is asked for, an input is unreadable, a window fails.
pub fn run(args: &Args) -> Result<String, TranscribeError> {
    if args.device == Device::Cuda {
        return Err(TranscribeError::DeviceUnavailable);
    }
    let weights = ModelWeights::open(&args.model).map_err(|e| input(&args.model, e))?;
    let model = HostModel::new(&weights).map_err(|e| input(&args.model, e))?;
    let manifest = weights.manifest();
    let special = manifest
        .special_tokens()
        .map_err(|e| input(&args.model, e))?;
    let tokenizer =
        tokenizers::Tokenizer::from_file(&args.tokenizer).map_err(|e| input(&args.tokenizer, e))?;
    let system = system_name(&args.model, args.beam, HOST_DEVICE);
    let memo = Arc::new(EncodeMemo::default());
    let mut timings = Vec::new();
    let mut tokens_by_recording = BTreeMap::new();
    for recording in recordings(&args.windows, &args.recordings)? {
        let dir = args.windows.join(&recording);
        let mut file = dump::read(&dir)?;
        if let Some(limit) = args.limit_windows {
            file.doc.windows.truncate(limit);
        }
        let search = batched_search(
            manifest,
            file.doc.suppress_tokens.clone(),
            file.doc.suppress_blank,
            args.beam,
            None,
        )
        .map_err(|e| input(&args.model, e))?;
        let started = Instant::now();
        let features: Vec<Arc<[f32]>> = file
            .features(manifest.dims.num_mel_bins)
            .map_err(|e| input(&dir, e))?
            .into_iter()
            .map(Arc::from)
            .collect();
        let order: Vec<usize> = (0..features.len()).collect();
        let lane = LaneRun {
            model: &model,
            memo: &memo,
            search: &search,
            prompt: &file.doc.prompt,
            groups: args.groups,
            width: args.beam,
            steps_per_check: args.steps_per_check,
        };
        let tokens = lane.decode(&features, &order)?;
        let mut words = Vec::new();
        for (window, ids) in file.doc.windows.iter().zip(&tokens) {
            let text_ids: Vec<u32> = ids.iter().copied().filter(|t| *t < special.eot).collect();
            let text = tokenizer
                .decode(&text_ids, true)
                .map_err(|e| input(&args.tokenizer, e))?;
            words.extend(window_words(&text, window.span_s()));
        }
        let wall_s = started.elapsed().as_secs_f64();
        let audio_s = file.doc.samples as f64 / f64::from(file.doc.sample_rate);
        let hypothesis = Hypothesis {
            recording_id: file.doc.recording_id.clone(),
            system: system.clone(),
            system_meta: output::system_meta(args, HOST_DEVICE, file.doc.windows.len()),
            audio_sha256: file.doc.audio_sha256.clone(),
            duration_s: Some(audio_s),
            words,
        };
        hypothesis.write_to(&args.out)?;
        eprintln!(
            "{system} {recording}: {} words, {} windows, {:.3}x real time",
            hypothesis.words.len(),
            tokens.len(),
            audio_s / wall_s.max(f64::MIN_POSITIVE)
        );
        timings.push(FileTiming {
            recording_id: file.doc.recording_id,
            audio_s,
            wall_s,
        });
        tokens_by_recording.insert(recording, tokens);
    }
    write_side_files(&args.out, &system, &timings, &tokens_by_recording)?;
    Ok(system)
}
