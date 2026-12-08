//! `ot-whisper-bench transcribe` (WN plan sections 3.4 and 5.6): whole recordings through the
//! decode lane, on the windows and prompt the faster-whisper oracle decoded, written as
//! `ot-parity-hyp/v1` hypotheses for `scripts/score_asr_parity.py`.
//!
//! Input is the oracle's window dump ([`dump`]); the bench builds no prompt and no window plan.
//! Features are the f64 host log-mel in faster-whisper's padding mode. `--device cuda` decodes on
//! `ot_whisper::cuda::CudaLane` (FP16, step graphs, CTranslate2's FP16 search arithmetic, as the
//! GPU baseline runs); `--device cpu` on the native CPU backend (`ot_whisper::cpu`, FP32, a pool
//! of `--threads`); `--device host` on the FP32 host reference. `--device-mel` computes the
//! features with the `wmel` kernels instead (plan section 5.4), read back for the lane until LN-C5
//! makes its input device-resident. `--device-pcm` is that device-resident path (D16): the
//! recording's PCM is uploaded once ([`device_pcm`]) and every window is gathered, featurised
//! and encoded on the device, so no feature crosses PCIe. Every run records the bytes it copied
//! by direction and kind in `system_meta` (`h2d_bytes`, `d2h_bytes`, and MB per audio hour).
//!
//! Words and their times come from the alignment replay (plan section 5.9): every window asks
//! the lane to align its best hypothesis, and [`words`] runs the matrices through the DTW and
//! the shared word module exactly as faster-whisper's batched pipeline does with
//! `word_timestamps=True`, so both sides' timing columns measure words. `system_meta` records
//! the bytes the alignments moved off the device (`alignment_d2h_bytes`, and per audio hour).
//!
//! Output, beside faster-whisper's own (`oracle_real_faster_whisper.py hyp`):
//! `<out>/<system>/<recording>.json` (the hypotheses), `<out>/timing.<system>.json` and
//! `<out>/tokens.<system>.json` (each window's tokens, for a token comparison with the oracle's).

pub(crate) mod device_pcm;
pub(crate) mod dump;
mod output;
pub(crate) mod words;

use std::collections::BTreeMap;
use std::num::NonZeroUsize;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Instant;

use cudakit::Tuning;
use ot_whisper::cpu::{Compute, CpuModel, CpuStepper};
use ot_whisper::cuda::model::{ModelOptions, TuneOptions};
use ot_whisper::cuda::{CudaLane, DeviceError, DeviceModel, StepLaunch};
use ot_whisper::input::WindowSource;
use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::lane::host::{EncodeMemo, HostLane, ModelStepper};
use ot_whisper::lane::{LaneDevice, LaneRules, LaneShape};
use ot_whisper::mel::device::DeviceMel;
use ot_whisper::observe::{ModelObserver, NoObserver, TransferCounts};
use ot_whisper::parity::Hypothesis;
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::Arithmetic;
use ot_whisper::weights::ModelWeights;

use crate::lane_run::{
    CPU_DEVICE, CUDA_DEVICE, Decoded, HOST_DEVICE, Windows, batched_search, decode,
};
use device_pcm::BenchPcm;
pub(crate) use output::{FileTiming, write_side_files};

/// The device the lane runs on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Device {
    /// The CUDA lane device on ordinal 0 of `CUDA_VISIBLE_DEVICES` (never a card in
    /// `OT_FORBIDDEN_GPUS`).
    Cuda,
    /// The native CPU backend (`ot_whisper::cpu`) on a pool of `threads`.
    Cpu {
        /// Threads of the pool.
        threads: NonZeroUsize,
    },
    /// The FP32 host reference: exact, and hours per recording on a real model.
    Host,
}

/// What `transcribe` was asked to do.
#[derive(Debug, Clone)]
pub(crate) struct Args {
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
    /// Log-mel on the device (`wmel`) instead of the f64 host reference; `cuda` only.
    pub device_mel: bool,
    /// Windows read from the recording's PCM on the device (D16); `cuda` only.
    pub device_pcm: bool,
    /// The models volume of the tune file (`<dir>/engine/tune/`): its GEMM algorithms are used
    /// and the ones it lacks recorded and written after the run (WN-9); `cuda` only.
    pub tune_dir: Option<PathBuf>,
    /// Time the candidates of a product the tune file lacks instead of taking the heuristic's
    /// first.
    pub tune: bool,
    /// Output directory.
    pub out: PathBuf,
}

/// A failed `transcribe`.
#[derive(Debug, thiserror::Error)]
pub(crate) enum TranscribeError {
    /// No GPU runtime was opened.
    #[error(transparent)]
    Gpu(#[from] crate::gpu::GpuError),
    /// The model could not be put on the device or the lane not built.
    #[error(transparent)]
    Device(#[from] DeviceError),
    /// The device log-mel failed.
    #[error(transparent)]
    Mel(#[from] crate::mel::MelBenchError),
    /// The options do not go together.
    #[error("{0}")]
    Usage(&'static str),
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
    /// The tune file could not be written.
    #[error(transparent)]
    Tune(#[from] ot_whisper::tune::TuneError),
    /// A recording's words could not be assembled.
    #[error(transparent)]
    Words(#[from] words::WordsError),
}

fn input(path: &Path, e: impl std::fmt::Display) -> TranscribeError {
    TranscribeError::Input(path.to_path_buf(), e.to_string())
}

/// The system label of a run: engine, version, model directory name, beam and device.
#[must_use]
pub(crate) fn system_name(model: &Path, beam: usize, device: &str) -> String {
    let name = model
        .file_name()
        .map_or_else(|| "model".to_owned(), |n| n.to_string_lossy().into_owned());
    format!(
        "otw{}-{name}-beam{beam}-{device}",
        env!("CARGO_PKG_VERSION")
    )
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
/// [`TranscribeError`]: no GPU, an unreadable input, a device or a window failure.
pub(crate) fn run(args: &Args) -> Result<String, TranscribeError> {
    let weights = ModelWeights::open(&args.model).map_err(|e| input(&args.model, e))?;
    let dims = weights.manifest().dims;
    let heads = weights.manifest().alignment_heads.clone();
    let shape = LaneShape::of_model(&dims, args.groups, args.beam).aligning(heads.len());
    match args.device {
        Device::Host | Device::Cpu { .. } if args.device_mel => Err(TranscribeError::Usage(
            "--device-mel needs --device cuda: the log-mel kernels run on the GPU",
        )),
        Device::Host | Device::Cpu { .. } if args.device_pcm => Err(TranscribeError::Usage(
            "--device-pcm needs --device cuda: the device front end runs on the GPU",
        )),
        Device::Host | Device::Cpu { .. } if args.tune_dir.is_some() => {
            Err(TranscribeError::Usage(
                "--tune-dir needs --device cuda: the tuned algorithms are cuBLASLt's",
            ))
        }
        Device::Cuda if args.device_mel && args.device_pcm => Err(TranscribeError::Usage(
            "--device-pcm already computes the log-mel on the device; drop --device-mel",
        )),
        Device::Host => {
            let model = HostModel::new(&weights).map_err(|e| input(&args.model, e))?;
            let memo = Arc::new(EncodeMemo::default());
            let backend = Backend {
                device: HOST_DEVICE,
                arithmetic: Arithmetic::F32,
                mel: None,
                pcm: None,
                counts: None,
            };
            transcribe_all(args, &weights, backend, |rules| {
                let stepper = ModelStepper::new(&model, shape.rows(), shape.positions)
                    .with_memo(Arc::clone(&memo));
                Ok(
                    HostLane::new(stepper, shape, rules.clone())
                        .with_alignment_heads(heads.clone()),
                )
            })
        }
        Device::Cpu { threads } => {
            let model = HostModel::new(&weights).map_err(|e| input(&args.model, e))?;
            let compute = Compute::new(threads.get()).map_err(|e| input(&args.model, e))?;
            let model =
                CpuModel::new(model, Arc::new(compute)).map_err(|e| input(&args.model, e))?;
            let backend = Backend {
                device: CPU_DEVICE,
                arithmetic: Arithmetic::F32,
                mel: None,
                pcm: None,
                counts: None,
            };
            transcribe_all(args, &weights, backend, |rules| {
                let stepper = CpuStepper::new(&model, shape.rows(), shape.positions);
                Ok(
                    HostLane::new(stepper, shape, rules.clone())
                        .with_alignment_heads(heads.clone()),
                )
            })
        }
        Device::Cuda => cuda(args, &weights, shape, &heads),
    }
}

/// The CUDA arm of [`run`]: the lane on ordinal 0, with the device log-mel or PCM when asked.
fn cuda(
    args: &Args,
    weights: &ModelWeights,
    shape: LaneShape,
    heads: &[[usize; 2]],
) -> Result<String, TranscribeError> {
    let dims = weights.manifest().dims;
    let runtime = crate::gpu::open_runtime()?;
    let counts = Arc::new(TransferCounts::default());
    let options = ModelOptions {
        observer: Arc::clone(&counts) as Arc<dyn ModelObserver>,
        tune: args.tune_dir.clone().map(|models| TuneOptions {
            models,
            tuning: args.tune.then(Tuning::default),
        }),
    };
    let model = DeviceModel::with_options(&runtime, weights, options)?;
    let mel = if args.device_mel {
        let mel =
            DeviceMel::new(&runtime, dims.num_mel_bins).map_err(crate::mel::MelBenchError::from)?;
        Some((&runtime, mel))
    } else {
        None
    };
    let backend = Backend {
        device: if args.device_pcm {
            CUDA_DEVICE_PCM
        } else if args.device_mel {
            CUDA_DEVICE_MEL
        } else {
            CUDA_DEVICE
        },
        arithmetic: Arithmetic::F16,
        mel: mel.as_ref().map(|(r, m)| (*r, m)),
        pcm: args.device_pcm.then_some(&runtime),
        counts: Some(&counts),
    };
    let system = transcribe_all(args, weights, backend, |rules| {
        let lane =
            CudaLane::new(&model, shape, rules, StepLaunch::Graphs)?.with_alignment(heads)?;
        Ok(if args.device_pcm {
            lane.with_device_input()?
        } else {
            lane
        })
    })?;
    if let Some(origin) = model.tune_origin() {
        let wrote = model.save_tuning()?;
        eprintln!("{system}: tune file {origin:?}, written: {wrote}");
    }
    Ok(system)
}

/// The device label of a CUDA run whose log-mel ran on the device too.
const CUDA_DEVICE_MEL: &str = "cuda-fp16-devmel";

/// The device label of a CUDA run that read its windows from device PCM (D16).
const CUDA_DEVICE_PCM: &str = "cuda-fp16-devpcm";

/// What a run decodes on: its report name, the search arithmetic it reproduces, and the device
/// log-mel when the features are computed on the GPU.
#[derive(Clone, Copy)]
struct Backend<'a> {
    device: &'static str,
    arithmetic: Arithmetic,
    mel: Option<(&'a WhisperRuntime, &'a DeviceMel)>,
    /// The runtime the recording's PCM is uploaded to, for `--device-pcm`.
    pcm: Option<&'a WhisperRuntime>,
    /// What the device copied, for `system_meta`.
    counts: Option<&'a TransferCounts>,
}

/// Every recording through a lane device from `make`, built before each recording's clock
/// starts (the model is loaded once, as faster-whisper's timing excludes its load).
fn transcribe_all<D: LaneDevice>(
    args: &Args,
    weights: &ModelWeights,
    backend: Backend<'_>,
    mut make: impl FnMut(&LaneRules) -> Result<D, TranscribeError>,
) -> Result<String, TranscribeError> {
    let manifest = weights.manifest();
    let special = manifest
        .special_tokens()
        .map_err(|e| input(&args.model, e))?;
    let tokenizer =
        tokenizers::Tokenizer::from_file(&args.tokenizer).map_err(|e| input(&args.tokenizer, e))?;
    let system = system_name(&args.model, args.beam, backend.device);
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
            (args.beam, None),
            backend.arithmetic,
        )
        .map_err(|e| input(&args.model, e))?;
        let device = make(&LaneRules::of(&search.rules))?;
        let before = backend.counts.map(output::Transfers::of);
        let started = Instant::now();
        let inputs = window_inputs(backend, &file, manifest.dims.num_mel_bins, &dir)?;
        let order: Vec<usize> = (0..inputs.len()).collect();
        let requests =
            words::align_requests(&file.doc.prompt, special.no_timestamps, &file.doc.windows)?;
        let windows = Windows {
            inputs: &inputs,
            order: &order,
            prompt: &file.doc.prompt,
            search: &search,
            align: Some(&requests),
        };
        let decoded = decode(device, windows, args.steps_per_check)?;
        let language = words::language(&tokenizer, &file.doc.prompt);
        let cx = words::WordContext {
            tokenizer: &tokenizer,
            eot: special.eot,
            language: &language,
        };
        let (words, d2h_bytes) = words::file_words(&cx, &file.doc.windows, &decoded)?;
        let wall_s = started.elapsed().as_secs_f64();
        let audio_s = file.doc.samples as f64 / f64::from(file.doc.sample_rate);
        let mut system_meta = output::system_meta(args, backend.device, file.doc.windows.len());
        output::record_alignment(&mut system_meta, d2h_bytes, audio_s);
        if let (Some(before), Some(counts)) = (before, backend.counts) {
            output::Transfers::of(counts)
                .since(&before)
                .record(&mut system_meta, audio_s);
        }
        let tokens: Vec<Vec<u32>> = decoded.into_iter().map(|d: Decoded| d.tokens).collect();
        let hypothesis = Hypothesis {
            recording_id: file.doc.recording_id.clone(),
            system: system.clone(),
            system_meta,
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

/// What a recording's windows are decoded from: its PCM uploaded once (`--device-pcm`), the
/// device log-mel read back (`--device-mel`), or the f64 host log-mel.
fn window_inputs(
    backend: Backend<'_>,
    file: &dump::Dump,
    n_mels: usize,
    dir: &Path,
) -> Result<Vec<WindowSource>, TranscribeError> {
    if let Some(runtime) = backend.pcm {
        let observer: &dyn ModelObserver = match backend.counts {
            Some(c) => c,
            None => &NoObserver,
        };
        let source = Arc::new(BenchPcm::upload(runtime, &file.pcm, observer)?);
        return Ok(device_pcm::windows(&source, &file.doc.windows));
    }
    let features = match backend.mel {
        Some((runtime, mel)) => {
            let pcm: Vec<Vec<i16>> = file
                .doc
                .windows
                .iter()
                .map(|w| file.window_pcm(w))
                .collect();
            ot_whisper::mel::device::host_features(runtime, mel, &pcm)
                .map_err(crate::mel::MelBenchError::from)?
        }
        None => file.features(n_mels).map_err(|e| input(dir, e))?,
    };
    Ok(features
        .into_iter()
        .map(|f| Arc::<[f32]>::from(f).into())
        .collect())
}
