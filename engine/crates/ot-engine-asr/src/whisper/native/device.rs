//! The executor built on the device thread, on the device the model runs on.
//!
//! - [`NativeDevice::Cuda`]: `ot_whisper`'s CUDA lane on ordinal 0 of the visible cards (FP16
//!   storage, FP32 accumulation, CTranslate2's FP16 search arithmetic, as the GPU baseline
//!   runs), its features from the device log-mel.
//! - [`NativeDevice::Cpu`]: the native CPU backend (`ot_whisper::cpu`): the
//!   reference's graph and weights on `ot-cpu`, on the engine's one CPU pool, on the
//!   host decode lane, with the f64 host log-mel. What CPU-only hosts and the lite image serve.
//! - [`NativeDevice::Host`]: the FP32 host reference lane and the f64 host log-mel. Exact and
//!   slow; the oracle the CPU backend is judged against, for tests and checks.
//!
//! Everything here lives on the device thread (`resident`): the CUDA runtime, the
//! model's device weights and both lanes borrow one another, so they are built in one stack frame
//! (`WhisperDevice`) and the device thread serves the executor inside it. One model per device
//! thread: every job's windows share these weights and this lane.

use std::cell::RefCell;
use std::ops::Range;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Weak};

use ot_engine_gpu::pcm::PcmArena;
use ot_whisper::cpu::{Compute, CpuModel, CpuStepper};
use ot_whisper::cuda::DeviceError;
use ot_whisper::cuda::footprint::LaneFootprint;
use ot_whisper::cuda::model::{ModelOptions, TuneOptions};
use ot_whisper::cuda::{CudaLane, DeviceModel, StepLaunch};
use ot_whisper::input::{PcmSource, PcmWindow, WindowSource};
use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::lane::host::{HostLane, ModelStepper};
use ot_whisper::lane::{LaneConfig, LaneDevice, LaneRules, LaneShape, WhisperLane};
use ot_whisper::manifest::{Dims, Manifest};
use ot_whisper::mel::PadMode;
use ot_whisper::mel::device::{DeviceMel, HOST_FEATURES_BATCH, host_features_padded};
use ot_whisper::observe::{ModelObserver, NoObserver};
use ot_whisper::reference::align::AlignPost;
use ot_whisper::reference::mel::log_mel;
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::WindowSearch;
use ot_whisper::residency::{
    LaneLeaseError, LeasedLane, Leases, fit_lane, lease_lane, mel_bytes, resident_bytes,
    weights_bytes, with_groups,
};
use ot_whisper::weights::ModelWeights;

use super::devpcm::{JobPages, Unplaced, pages_of};
use super::engine::{CoveredLeases, Unbudgeted};
use super::exec::{Exec, Featurize, JobPlan, Lanes, OnFault};
use super::feed::Feed;
use super::resident::{Device, Exit, Progress, Resident};
use super::text::WhisperText;
use super::ticking::Ticking;
use crate::error::AsrError;

/// Where the model runs.
#[derive(Debug, Clone)]
pub enum NativeDevice {
    /// The CUDA lane.
    Cuda {
        /// Steps launched as captured graphs (`true`) or kernel by kernel.
        graphs: bool,
    },
    /// The native CPU backend.
    Cpu {
        /// The pool the model computes on: the engine's one CPU pool, which the server built
        /// from the `[cpu]` budget and every other CPU model shares.
        compute: Arc<Compute>,
    },
    /// The FP32 host reference.
    Host,
}

/// The decode lane's geometry: `groups` windows at once, `width` rows each (the widest beam),
/// a host check every `steps_per_check` steps.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LaneSizes {
    /// Groups `G`.
    pub groups: usize,
    /// Rows per group `W`.
    pub width: usize,
    /// Decode steps per check.
    pub steps_per_check: usize,
    /// Whether the lane keeps capture rows for decode capture, which live AlignAtt reads; batch
    /// alignment runs in passes with their own buffers and needs none.
    pub decode_capture: bool,
}

/// What the device thread builds the executor from, at every load.
pub(crate) struct Setup {
    pub weights: ModelWeights,
    pub text: Arc<WhisperText>,
    pub rules: LaneRules,
    pub lid_rules: LaneRules,
    pub lid_search: WindowSearch,
    pub sizes: LaneSizes,
    pub device: NativeDevice,
    pub on_fault: OnFault,
    pub feed: Arc<Feed>,
    pub budget: Budget,
}

/// Where the model reports, where it persists its tuning, and its DevicePcm arena.
#[derive(Clone)]
pub struct Budget {
    /// Receives the model's copies and executions (the engine's metrics).
    pub observer: Arc<dyn ModelObserver>,
    /// The models volume its tuned GEMM algorithms persist under (`<volume>/engine/tune/`);
    /// `None` takes cuBLASLt's first heuristic and stores nothing.
    pub tune: Option<PathBuf>,
    /// The DevicePcm arena (`gpu.pcm_arena_mb`): with one, the CUDA lane reads a job's spool
    /// windows from PCM pages on the device and uploads no features; `None` featurises every
    /// window on the host.
    pub pcm_arena: Option<Arc<PcmArena>>,
}

impl std::fmt::Debug for Budget {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Budget")
            .field("tune", &self.tune)
            .field("device_pcm", &self.pcm_arena.is_some())
            .finish_non_exhaustive()
    }
}

impl Default for Budget {
    fn default() -> Self {
        Self {
            observer: Arc::new(NoObserver),
            tune: None,
            pcm_arena: None,
        }
    }
}

/// The tune options of a model whose GEMM algorithms persist under the models volume `models`:
/// a product the file lacks is tuned by timing (cudakit's `Tuning` defaults, whose 1.05
/// margin keeps near-ties from flipping between processes) and recorded, so the first load tunes
/// and writes `<models>/engine/tune/<key>.json` and every later load reads it. `None` takes
/// cuBLASLt's first heuristic and stores nothing.
pub(crate) fn tune_options(models: Option<PathBuf>) -> Option<TuneOptions> {
    models.map(|models| TuneOptions {
        models,
        tuning: Some(cudakit::Tuning::default()),
    })
}

/// Each live job's pages, by a weak handle on its plan (dropped once the plan is).
type LiveJobs = RefCell<Vec<(Weak<JobPlan>, Arc<JobPages>)>>;

struct CudaFeatures<'m, 'r> {
    runtime: &'r WhisperRuntime,
    model: &'m DeviceModel<'r>,
    mel: DeviceMel,
    /// The arena, and each live job's pages (dropped once its plan is).
    pcm: Option<(Arc<PcmArena>, LiveJobs)>,
}

/// `job`'s pages, made on its first window; pages of finished jobs are dropped here.
fn job_pages(jobs: &LiveJobs, job: &Arc<JobPlan>) -> Arc<JobPages> {
    let mut jobs = jobs.borrow_mut();
    jobs.retain(|(plan, _)| plan.strong_count() > 0);
    if let Some((_, pages)) = jobs
        .iter()
        .find(|(plan, _)| plan.upgrade().is_some_and(|p| Arc::ptr_eq(&p, job)))
    {
        return Arc::clone(pages);
    }
    let pages = JobPages::new();
    jobs.push((Arc::downgrade(job), Arc::clone(&pages)));
    pages
}

impl Featurize for CudaFeatures<'_, '_> {
    fn n_mels(&self) -> usize {
        self.mel.n_mels()
    }

    fn features(&self, pcm: &[Vec<i16>], mode: PadMode) -> Result<Vec<Vec<f32>>, AsrError> {
        host_features_padded(self.runtime, &self.mel, pcm, mode)
            .map_err(|e| AsrError::Backend(format!("device log-mel: {e}")))
    }

    fn device_window(
        &self,
        job: &Arc<JobPlan>,
        spans: &[Range<u64>],
    ) -> Option<(WindowSource, u64)> {
        let (arena, jobs) = self.pcm.as_ref()?;
        let spool = job.source.as_ref()?;
        let pages = job_pages(jobs, job);
        let io = (self.runtime, self.model.observer());
        match pages.ensure(pages_of(spans), io, arena, &**spool) {
            Ok(uploaded) => {
                let source: Arc<dyn PcmSource> = pages;
                let window = PcmWindow {
                    source,
                    ranges: spans.to_vec(),
                };
                Some((window.into(), uploaded))
            }
            Err(Unplaced::NoRoom) => None,
            Err(Unplaced::Failed(e)) => {
                tracing::warn!(error = %e, "a window's PCM did not reach the device; it is featurised on the host");
                None
            }
        }
    }

    fn idle(&self) {
        if let Some((_, jobs)) = &self.pcm {
            jobs.borrow_mut()
                .retain(|(plan, _)| plan.strong_count() > 0);
        }
        // Products first planned in the run that just ended were tuned: persist them now, not
        // only at shutdown, so a process that is killed still leaves its tune file.
        if let Err(e) = self.model.save_tuning() {
            tracing::warn!(error = %e, "the tuned GEMM algorithms were not saved; the next start plans them again");
        }
    }
}

struct HostFeatures {
    n_mels: usize,
}

impl Featurize for HostFeatures {
    fn n_mels(&self) -> usize {
        self.n_mels
    }

    #[expect(
        clippy::cast_possible_truncation,
        reason = "the f64 reference rounded to the model's f32 input"
    )]
    fn features(&self, pcm: &[Vec<i16>], mode: PadMode) -> Result<Vec<Vec<f32>>, AsrError> {
        pcm.iter()
            .map(|p| {
                log_mel(p, self.n_mels, mode)
                    .map(|m| m.into_iter().map(|v| v as f32).collect())
                    .map_err(|e| AsrError::Backend(format!("log-mel: {e}")))
            })
            .collect()
    }
}

/// The frame builder of the device thread ([`super::resident`]): the CUDA lane or the host
/// reference, built from one [`Setup`] as often as the model is loaded.
pub(crate) struct WhisperDevice {
    setup: Setup,
}

impl WhisperDevice {
    pub(crate) fn new(setup: Setup) -> Self {
        Self { setup }
    }
}

impl Device for WhisperDevice {
    fn with_resident(
        &mut self,
        budget: Option<u64>,
        progress: &Progress,
        serve: &mut dyn FnMut(&mut dyn Resident) -> Exit,
    ) -> Result<Exit, String> {
        let shape = decode_shape(&self.setup, budget)?;
        // Only the host lanes tick (`resident`, "The watchdog"): a CUDA step that does not
        // answer in time is a hang.
        match &self.setup.device {
            NativeDevice::Cuda { graphs } => cuda(&self.setup, (*graphs, shape), budget, serve),
            NativeDevice::Cpu { compute } => {
                cpu(&self.setup, Arc::clone(compute), progress, shape, serve)
            }
            NativeDevice::Host => host(&self.setup, progress, shape, serve),
        }
    }
}

/// How the card's registry sizes the model: its resident bytes
/// (`ot_whisper::residency::resident_bytes`) at the slot's decode lane and at one group, and the
/// decode lane that fits a lease (`ot_whisper::residency::fit_lane`). The loader answers the
/// registry with it and the device thread builds the lane with it, so both pick the same groups.
#[derive(Debug, Clone)]
pub(crate) struct LaneSizing {
    dims: Dims,
    decode: LaneShape,
    detect: LaneShape,
    device_input: bool,
    /// Resident bytes at the slot's lane: the most the model leases.
    pub(crate) largest: u64,
    /// Resident bytes at a lane of one group: the least it can be served in.
    pub(crate) smallest: u64,
}

impl LaneSizing {
    pub(crate) fn new(setup: &Setup) -> Result<Self, String> {
        let device_input =
            setup.budget.pcm_arena.is_some() && matches!(setup.device, NativeDevice::Cuda { .. });
        let manifest = setup.weights.manifest();
        Self::of(
            &manifest.dims,
            manifest.alignment_heads.len(),
            setup.sizes,
            device_input,
        )
    }

    /// The sizing of a model of `dims` whose decode lane `sizes` shapes, aligning on `aligning`
    /// heads, reading its windows from the device PCM arena (`device_input`) or from host features.
    /// [`Self::new`] over a loaded model, and [`slot_lease`] over an export not yet loaded, size
    /// the same bytes.
    pub(crate) fn of(
        dims: &Dims,
        aligning: usize,
        sizes: LaneSizes,
        device_input: bool,
    ) -> Result<Self, String> {
        let (decode, detect) = shapes_of(dims, aligning, sizes);
        let resident = |decode: &LaneShape| {
            resident_bytes(dims, (decode, &detect), device_input, HOST_FEATURES_BATCH)
                .map_err(|e| e.to_string())
        };
        Ok(Self {
            largest: resident(&decode)?,
            smallest: resident(&with_groups(&decode, 1))?,
            dims: *dims,
            decode,
            detect,
            device_input,
        })
    }

    /// The decode lane of the most groups, up to the slot's, whose resident model fits in
    /// `room` bytes, and those bytes; `None` when one group does not fit.
    pub(crate) fn fit(&self, room: u64) -> Result<Option<(LaneShape, u64)>, String> {
        fit_lane(
            &self.dims,
            (&self.decode, &self.detect),
            self.device_input,
            HOST_FEATURES_BATCH,
            room,
        )
        .map_err(|e| e.to_string())
    }
}

fn shapes(setup: &Setup) -> (LaneShape, LaneShape) {
    let manifest = setup.weights.manifest();
    shapes_of(&manifest.dims, manifest.alignment_heads.len(), setup.sizes)
}

fn shapes_of(dims: &Dims, aligning: usize, s: LaneSizes) -> (LaneShape, LaneShape) {
    (
        with_decode_capture(
            LaneShape::of_model(dims, s.groups, s.width).aligning(aligning),
            s.decode_capture,
        ),
        LaneShape::of_model(dims, 1, 1),
    )
}

fn with_decode_capture(shape: LaneShape, decode_capture: bool) -> LaneShape {
    if decode_capture {
        shape.capturing_decode()
    } else {
        shape
    }
}

/// What a Whisper export leases from the card, in bytes, before anything is loaded.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SlotLease {
    /// The FP16 weights (`ot_whisper::residency::weights_bytes`).
    pub weights: u64,
    /// The whole resident model at the slot's decode lane: `LaneSizing::largest`.
    pub largest: u64,
    /// The whole resident model at a lane of one group: `LaneSizing::smallest`.
    pub smallest: u64,
}

/// The lease of the export in `dir` with a decode lane of `sizes`, by the sizing the card's
/// registry leases at load (`LaneSizing`), read from the export's `manifest.json` alone.
/// `device_input` is whether the lane reads its windows from the device PCM arena.
///
/// # Errors
/// Why the export cannot be sized: no readable manifest in `dir`, or dimensions the lane cannot
/// take.
pub fn slot_lease(dir: &Path, sizes: LaneSizes, device_input: bool) -> Result<SlotLease, String> {
    let manifest = Manifest::load(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    let sizing = LaneSizing::of(
        &manifest.dims,
        manifest.alignment_heads.len(),
        sizes,
        device_input,
    )?;
    Ok(SlotLease {
        weights: weights_bytes(&manifest.dims),
        largest: sizing.largest,
        smallest: sizing.smallest,
    })
}

fn lanes<D: LaneDevice, L: LaneDevice>(
    setup: &Setup,
    decode: D,
    detect: L,
) -> Result<Lanes<D, L>, String> {
    let steps_per_check = setup.sizes.steps_per_check;
    let lane = WhisperLane::new(
        decode,
        LaneConfig {
            steps_per_check,
            rules: setup.rules.clone(),
        },
    )
    .map_err(|e| e.to_string())?
    .with_observer(Arc::clone(&setup.budget.observer));
    let lid = WhisperLane::new(
        detect,
        LaneConfig {
            steps_per_check,
            rules: setup.lid_rules.clone(),
        },
    )
    .map_err(|e| e.to_string())?;
    Ok((lane, lid))
}

/// The executor over built lanes.
fn exec<D: LaneDevice, L: LaneDevice, F: Featurize>(
    setup: &Setup,
    lanes: Lanes<D, L>,
    features: F,
) -> Result<Exec<D, L, F>, String> {
    Exec::new(
        lanes,
        setup.lid_search.clone(),
        features,
        Arc::clone(&setup.text),
        (Arc::clone(&setup.on_fault), Arc::clone(&setup.feed)),
    )
    .map_err(|e| format!("the delivery thread did not start: {e}"))
}

/// The CUDA frame over the decode lane of [`decode_shape`]. With a `budget` (the registry's lease
/// of the whole resident model) the lanes are built in what the weights and the log-mel batch
/// leave of it ([`CoveredLeases`]); without one (`NativeResidence::Fixed`) nothing is counted.
fn cuda(
    setup: &Setup,
    lane: (bool, LaneShape),
    budget: Option<u64>,
    serve: &mut dyn FnMut(&mut dyn Resident) -> Exit,
) -> Result<Exit, String> {
    match budget {
        Some(bytes) => {
            let dims = &setup.weights.manifest().dims;
            let fixed = weights_bytes(dims) + mel_bytes(dims.num_mel_bins, HOST_FEATURES_BATCH);
            let leases = CoveredLeases::new(bytes.saturating_sub(fixed));
            cuda_in(setup, lane, &leases, serve)
        }
        None => cuda_in(setup, lane, &Unbudgeted, serve),
    }
}

/// The decode lane a frame builds: with a `budget` (the registry's lease of the whole resident
/// model) the most groups that lease was sized for ([`LaneSizing::fit`]), so the lane never holds
/// more windows than it leased for; without one, the slot's lane.
fn decode_shape(setup: &Setup, budget: Option<u64>) -> Result<LaneShape, String> {
    let Some(bytes) = budget else {
        return Ok(shapes(setup).0);
    };
    let (shape, _) = LaneSizing::new(setup)?.fit(bytes)?.ok_or_else(|| {
        format!("a lease of {bytes} bytes holds no lane of this model, not even one group")
    })?;
    Ok(shape)
}

/// The alignment a lane runs: the manifest's heads and their post-processing.
type LaneAlignment<'a> = (&'a [[usize; 2]], AlignPost);

/// A lane of `shape` built in memory leased from `leases`; a refusal or an allocation that runs
/// out of memory retries once at half the groups (`ot_whisper::residency::lease_lane`).
fn leased<'m, 'r, L: Leases>(
    leases: &L,
    model: &'m DeviceModel<'r>,
    (shape, rules, launch): (LaneShape, &LaneRules, StepLaunch),
    (align, device_input): (Option<LaneAlignment<'_>>, bool),
) -> Result<LeasedLane<CudaLane<'m, 'r>, L::Lease>, String> {
    let dims = model.dims();
    lease_lane(
        leases,
        shape,
        |s| LaneFootprint::of(&dims, s, device_input),
        |s| {
            let mut lane = CudaLane::new(model, s, rules, launch)?;
            if let Some((heads, post)) = align {
                lane = lane.with_alignment(heads, post)?;
            }
            if device_input {
                lane = lane.with_device_input()?;
            }
            Ok(lane)
        },
    )
    .map_err(|e: LaneLeaseError<DeviceError>| e.to_string())
}

fn cuda_in<L: Leases>(
    setup: &Setup,
    (graphs, shape): (bool, LaneShape),
    leases: &L,
    serve: &mut dyn FnMut(&mut dyn Resident) -> Exit,
) -> Result<Exit, String> {
    let runtime = WhisperRuntime::open(0, cudakit::Options::default())
        .map_err(|e| format!("the CUDA runtime did not open: {e}"))?;
    let options = ModelOptions {
        observer: Arc::clone(&setup.budget.observer),
        tune: tune_options(setup.budget.tune.clone()),
    };
    let model = DeviceModel::with_options(&runtime, &setup.weights, options)
        .map_err(|e| format!("the weights did not load: {e}"))?;
    // The model's own plans, so the mel product runs the one algorithm its tune file pins at
    // every batch size (batch invariance, WL-B).
    let mel = model
        .device_mel()
        .map_err(|e| format!("the device log-mel did not load: {e}"))?;
    let launch = if graphs {
        StepLaunch::Graphs
    } else {
        StepLaunch::Eager
    };
    let lid_shape = shapes(setup).1;
    let heads = setup.weights.manifest().alignment_heads.clone();
    let post = setup.weights.manifest().word_timing.post();
    let arena = setup.budget.pcm_arena.clone();
    let device_input = arena.is_some();
    let decode = leased(
        leases,
        &model,
        (shape, &setup.rules, launch),
        (Some((&heads, post)), device_input),
    )
    .map_err(|e| format!("the decode lanes did not build: {e}"))?;
    // Language detection reads its probe windows from the host: a few windows per file.
    let detect = leased(
        leases,
        &model,
        (lid_shape, &setup.lid_rules, launch),
        (None, false),
    )
    .map_err(|e| format!("the decode lanes did not build: {e}"))?;
    if decode.shape.groups != shape.groups {
        tracing::warn!(
            wanted = shape.groups,
            built = decode.shape.groups,
            "the Whisper lane was refused its memory and runs with fewer groups"
        );
    }
    // The leases live in this frame, as long as the lanes that use them.
    let (decode_lane, _decode_leases) = (decode.lane, decode.leases);
    let (detect_lane, _detect_leases) = (detect.lane, detect.leases);
    let lanes = lanes(setup, decode_lane, detect_lane)?;
    let features = CudaFeatures {
        runtime: &runtime,
        model: &model,
        mel,
        pcm: arena.map(|a| (a, RefCell::default())),
    };
    let mut exec = exec(setup, lanes, features)?;
    let exit = serve(&mut exec);
    drop(exec);
    if let Err(e) = model.save_tuning() {
        tracing::warn!(error = %e, "the tuned GEMM algorithms were not saved; the next start plans them again");
    }
    Ok(exit)
}

fn host(
    setup: &Setup,
    progress: &Progress,
    shape: LaneShape,
    serve: &mut dyn FnMut(&mut dyn Resident) -> Exit,
) -> Result<Exit, String> {
    let model =
        HostModel::new(&setup.weights).map_err(|e| format!("the host model did not load: {e}"))?;
    let lid_shape = shapes(setup).1;
    let heads = setup.weights.manifest().alignment_heads.clone();
    let n_mels = setup.weights.manifest().dims.num_mel_bins;
    let decode = HostLane::new(
        Ticking::new(
            ModelStepper::new(&model, shape.rows(), shape.positions),
            progress.clone(),
        ),
        shape,
        setup.rules.clone(),
    )
    .with_alignment_heads(heads, setup.weights.manifest().word_timing.post());
    let detect = HostLane::new(
        Ticking::new(
            ModelStepper::new(&model, lid_shape.rows(), lid_shape.positions),
            progress.clone(),
        ),
        lid_shape,
        setup.lid_rules.clone(),
    );
    let lanes = lanes(setup, decode, detect)?;
    let mut exec = exec(setup, lanes, HostFeatures { n_mels })?;
    Ok(serve(&mut exec))
}

/// The CPU frame: one model and one pool, shared by the decode and detection lanes.
fn cpu(
    setup: &Setup,
    compute: Arc<Compute>,
    progress: &Progress,
    shape: LaneShape,
    serve: &mut dyn FnMut(&mut dyn Resident) -> Exit,
) -> Result<Exit, String> {
    let model =
        HostModel::new(&setup.weights).map_err(|e| format!("the CPU model did not load: {e}"))?;
    let model =
        CpuModel::new(model, compute).map_err(|e| format!("the CPU model did not load: {e}"))?;
    let lid_shape = shapes(setup).1;
    let heads = setup.weights.manifest().alignment_heads.clone();
    let n_mels = setup.weights.manifest().dims.num_mel_bins;
    let decode = HostLane::new(
        Ticking::new(
            CpuStepper::new(&model, shape.rows(), shape.positions),
            progress.clone(),
        ),
        shape,
        setup.rules.clone(),
    )
    .with_alignment_heads(heads, setup.weights.manifest().word_timing.post());
    let detect = HostLane::new(
        Ticking::new(
            CpuStepper::new(&model, lid_shape.rows(), lid_shape.positions),
            progress.clone(),
        ),
        lid_shape,
        setup.lid_rules.clone(),
    );
    let lanes = lanes(setup, decode, detect)?;
    let mut exec = exec(setup, lanes, HostFeatures { n_mels })?;
    Ok(serve(&mut exec))
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use super::tune_options;

    #[test]
    fn a_tune_volume_tunes_what_its_file_lacks_and_none_tunes_nothing() {
        let options = tune_options(Some(PathBuf::from("/models")));
        let tuning = options.as_ref().and_then(|o| o.tuning.as_ref());
        assert!(
            tuning.is_some(),
            "a first load must tune (and so write the tune file), not take the heuristic"
        );
        assert_eq!(options.map(|o| o.models), Some(PathBuf::from("/models")));
        assert!(tune_options(None).is_none());
    }
}
