//! The executor built on the model runner thread, on the device the model runs on.
//!
//! - [`NativeDevice::Cuda`]: `ot_whisper`'s CUDA lane on ordinal 0 of the visible cards (FP16
//!   storage, FP32 accumulation, CTranslate2's FP16 search arithmetic, as the GPU baseline
//!   runs), its features from the device log-mel (D16).
//! - [`NativeDevice::Host`]: the FP32 host reference lane and the f64 host log-mel. Exact and
//!   slow; for tests and checks without a GPU.
//!
//! Everything here lives on the runner thread: the CUDA runtime, the model's device weights and
//! both lanes borrow one another, so they are built in this stack frame and the runner's
//! [`Driver`] runs the executor inside it. One model per runner, one runner per model: every
//! job's windows share these weights and this lane.

use std::path::PathBuf;
use std::sync::Arc;
use std::sync::mpsc::SyncSender;

use ot_engine_gpu::runner::Driver;
use ot_engine_gpu::{Governor, ModelId, Residency};
use ot_whisper::cuda::DeviceError;
use ot_whisper::cuda::footprint::LaneFootprint;
use ot_whisper::cuda::model::{ModelOptions, TuneOptions};
use ot_whisper::cuda::{CudaLane, DeviceModel, StepLaunch};
use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::lane::host::{HostLane, ModelStepper};
use ot_whisper::lane::{LaneConfig, LaneDevice, LaneRules, LaneShape, WhisperLane};
use ot_whisper::mel::PadMode;
use ot_whisper::mel::device::{DeviceMel, host_features};
use ot_whisper::observe::{ModelObserver, NoObserver};
use ot_whisper::reference::mel::log_mel;
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::WindowSearch;
use ot_whisper::residency::{LaneLeaseError, LeasedLane, Leases, lease_lane, weights_bytes};
use ot_whisper::weights::ModelWeights;

use super::engine::{GovernorLeases, Unbudgeted};
use super::exec::{Exec, Featurize, Kind, Lanes, Work};
use super::feed::Feed;
use super::text::WhisperText;
use crate::error::AsrError;

/// Where the model runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NativeDevice {
    /// The CUDA lane.
    Cuda {
        /// Steps launched as captured graphs (`true`) or kernel by kernel.
        graphs: bool,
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
}

/// What the runner thread builds the executor from.
pub(crate) struct Setup {
    pub weights: ModelWeights,
    pub text: Arc<WhisperText>,
    pub rules: LaneRules,
    pub lid_rules: LaneRules,
    pub lid_search: WindowSearch,
    pub sizes: LaneSizes,
    pub device: NativeDevice,
    pub ready: SyncSender<Result<(), String>>,
    pub on_fault: Box<dyn Fn(&str) + Send>,
    pub feed: Arc<Feed>,
    pub budget: Budget,
}

/// Where the model reports and what memory it may take.
#[derive(Clone)]
pub struct Budget {
    /// Receives the model's copies and executions (the engine's metrics).
    pub observer: Arc<dyn ModelObserver>,
    /// The models volume its tuned GEMM algorithms persist under (`<volume>/engine/tune/`);
    /// `None` takes cuBLASLt's first heuristic and stores nothing.
    pub tune: Option<PathBuf>,
    /// The engine's VRAM governor, the model's id in it and its residency; `None` leases
    /// nothing (the host lane, or an engine without a card budget).
    pub governor: Option<(Arc<dyn Governor>, ModelId, Residency)>,
}

impl std::fmt::Debug for Budget {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Budget")
            .field("tune", &self.tune)
            .field("governed", &self.governor.is_some())
            .finish_non_exhaustive()
    }
}

impl Default for Budget {
    fn default() -> Self {
        Self {
            observer: Arc::new(NoObserver),
            tune: None,
            governor: None,
        }
    }
}

/// The tune options of a model whose GEMM algorithms persist under the models volume `models`
/// (WN-9): a product the file lacks is tuned by timing (cudakit's `Tuning` defaults, whose 1.05
/// margin keeps near-ties from flipping between processes) and recorded, so the first load tunes
/// and writes `<models>/engine/tune/<key>.json` and every later load reads it. `None` takes
/// cuBLASLt's first heuristic and stores nothing.
pub(crate) fn tune_options(models: Option<PathBuf>) -> Option<TuneOptions> {
    models.map(|models| TuneOptions {
        models,
        tuning: Some(cudakit::Tuning::default()),
    })
}

struct CudaFeatures<'m, 'r> {
    runtime: &'r WhisperRuntime,
    model: &'m DeviceModel<'r>,
    mel: DeviceMel,
}

impl Featurize for CudaFeatures<'_, '_> {
    fn n_mels(&self) -> usize {
        self.mel.n_mels()
    }

    fn features(&self, pcm: &[Vec<i16>]) -> Result<Vec<Vec<f32>>, AsrError> {
        host_features(self.runtime, &self.mel, pcm)
            .map_err(|e| AsrError::Backend(format!("device log-mel: {e}")))
    }

    fn idle(&self) {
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
    fn features(&self, pcm: &[Vec<i16>]) -> Result<Vec<Vec<f32>>, AsrError> {
        pcm.iter()
            .map(|p| {
                log_mel(p, self.n_mels, PadMode::FeaturesZero)
                    .map(|m| m.into_iter().map(|v| v as f32).collect())
                    .map_err(|e| AsrError::Backend(format!("log-mel: {e}")))
            })
            .collect()
    }
}

/// Builds the executor on this thread and drives it until the runner stops. A failure before
/// the executor exists is sent on `ready` and the runner closes.
pub(crate) fn run(driver: Driver<Work, Kind>, setup: Setup) {
    match setup.device {
        NativeDevice::Cuda { graphs } => run_cuda(driver, setup, graphs),
        NativeDevice::Host => run_host(driver, setup),
    }
}

fn shapes(setup: &Setup) -> (LaneShape, LaneShape) {
    let manifest = setup.weights.manifest();
    let dims = &manifest.dims;
    let s = setup.sizes;
    (
        LaneShape::of_model(dims, s.groups, s.width).aligning(manifest.alignment_heads.len()),
        LaneShape::of_model(dims, 1, 1),
    )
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
    .map_err(|e| e.to_string())?;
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

fn drive<D: LaneDevice, L: LaneDevice, F: Featurize>(
    driver: Driver<Work, Kind>,
    setup: Setup,
    built: Result<Lanes<D, L>, String>,
    features: F,
) {
    match built {
        Ok(lanes) => {
            let mut exec = Exec::new(
                lanes,
                setup.lid_search,
                features,
                setup.text,
                (setup.on_fault, setup.feed),
            );
            // The constructor may have given up waiting; the runner then serves nobody.
            let _ = setup.ready.send(Ok(()));
            driver.drive(&mut exec);
        }
        Err(e) => {
            let _ = setup.ready.send(Err(e));
        }
    }
}

fn run_cuda(driver: Driver<Work, Kind>, setup: Setup, graphs: bool) {
    match setup.budget.governor.clone() {
        Some((governor, model, residency)) => {
            let weights_bytes = weights_bytes(&setup.weights.manifest().dims);
            // Leased before the upload; dropped (given back) when the runner stops.
            let _weights = match governor.lease_weights(&model, weights_bytes, residency) {
                Ok(lease) => lease,
                Err(e) => {
                    let _ = setup
                        .ready
                        .send(Err(format!("the weights' VRAM lease was refused: {e}")));
                    return;
                }
            };
            let leases = GovernorLeases { governor, model };
            run_cuda_in(driver, setup, graphs, &leases);
        }
        None => run_cuda_in(driver, setup, graphs, &Unbudgeted),
    }
}

/// A lane of `shape` built in memory leased from `leases`; a refusal or an allocation that runs
/// out of memory retries once at half the groups (`ot_whisper::residency::lease_lane`).
fn leased<'m, 'r, L: Leases>(
    leases: &L,
    model: &'m DeviceModel<'r>,
    (shape, rules, launch): (LaneShape, &LaneRules, StepLaunch),
    heads: Option<&[[usize; 2]]>,
) -> Result<LeasedLane<CudaLane<'m, 'r>, L::Lease>, String> {
    let dims = model.dims();
    lease_lane(
        leases,
        shape,
        |s| LaneFootprint::of(&dims, s, false),
        |s| {
            let lane = CudaLane::new(model, s, rules, launch)?;
            Ok(match heads {
                Some(h) => lane.with_alignment(h)?,
                None => lane,
            })
        },
    )
    .map_err(|e: LaneLeaseError<DeviceError>| e.to_string())
}

fn run_cuda_in<L: Leases>(driver: Driver<Work, Kind>, setup: Setup, graphs: bool, leases: &L) {
    let fail = |ready: &SyncSender<Result<(), String>>, what: &str, e: &dyn std::fmt::Display| {
        let _ = ready.send(Err(format!("{what}: {e}")));
    };
    let runtime = match WhisperRuntime::open(0, cudakit::Options::default()) {
        Ok(r) => r,
        Err(e) => return fail(&setup.ready, "the CUDA runtime did not open", &e),
    };
    let options = ModelOptions {
        observer: Arc::clone(&setup.budget.observer),
        tune: tune_options(setup.budget.tune.clone()),
    };
    let model = match DeviceModel::with_options(&runtime, &setup.weights, options) {
        Ok(m) => m,
        Err(e) => return fail(&setup.ready, "the weights did not load", &e),
    };
    let n_mels = setup.weights.manifest().dims.num_mel_bins;
    let mel = match DeviceMel::new(&runtime, n_mels) {
        Ok(m) => m,
        Err(e) => return fail(&setup.ready, "the device log-mel did not load", &e),
    };
    let launch = if graphs {
        StepLaunch::Graphs
    } else {
        StepLaunch::Eager
    };
    let (shape, lid_shape) = shapes(&setup);
    let heads = setup.weights.manifest().alignment_heads.clone();
    let decode = leased(leases, &model, (shape, &setup.rules, launch), Some(&heads));
    let detect = leased(leases, &model, (lid_shape, &setup.lid_rules, launch), None);
    let (decode, detect) = match (decode, detect) {
        (Ok(d), Ok(l)) => (d, l),
        (Err(e), _) | (_, Err(e)) => {
            return fail(&setup.ready, "the decode lanes did not build", &e);
        }
    };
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
    let built = lanes(&setup, decode_lane, detect_lane);
    drive(
        driver,
        setup,
        built,
        CudaFeatures {
            runtime: &runtime,
            model: &model,
            mel,
        },
    );
    if let Err(e) = model.save_tuning() {
        tracing::warn!(error = %e, "the tuned GEMM algorithms were not saved; the next start plans them again");
    }
}

fn run_host(driver: Driver<Work, Kind>, setup: Setup) {
    let model = match HostModel::new(&setup.weights) {
        Ok(m) => m,
        Err(e) => {
            let _ = setup
                .ready
                .send(Err(format!("the host model did not load: {e}")));
            return;
        }
    };
    let (shape, lid_shape) = shapes(&setup);
    let heads = setup.weights.manifest().alignment_heads.clone();
    let n_mels = setup.weights.manifest().dims.num_mel_bins;
    let decode = HostLane::new(
        ModelStepper::new(&model, shape.rows(), shape.positions),
        shape,
        setup.rules.clone(),
    )
    .with_alignment_heads(heads);
    let detect = HostLane::new(
        ModelStepper::new(&model, lid_shape.rows(), lid_shape.positions),
        lid_shape,
        setup.lid_rules.clone(),
    );
    let built = lanes(&setup, decode, detect);
    drive(driver, setup, built, HostFeatures { n_mels });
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
