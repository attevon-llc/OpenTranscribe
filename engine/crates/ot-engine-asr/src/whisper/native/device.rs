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

use std::sync::Arc;
use std::sync::mpsc::SyncSender;

use ot_engine_gpu::runner::Driver;
use ot_whisper::cuda::{CudaLane, DeviceModel, StepLaunch};
use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::lane::host::{HostLane, ModelStepper};
use ot_whisper::lane::{LaneConfig, LaneDevice, LaneRules, LaneShape, WhisperLane};
use ot_whisper::mel::PadMode;
use ot_whisper::mel::device::{DeviceMel, host_features};
use ot_whisper::reference::mel::log_mel;
use ot_whisper::reference::model::HostModel;
use ot_whisper::reference::search::WindowSearch;
use ot_whisper::weights::ModelWeights;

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
}

struct CudaFeatures<'r> {
    runtime: &'r WhisperRuntime,
    mel: DeviceMel,
}

impl Featurize for CudaFeatures<'_> {
    fn n_mels(&self) -> usize {
        self.mel.n_mels()
    }

    fn features(&self, pcm: &[Vec<i16>]) -> Result<Vec<Vec<f32>>, AsrError> {
        host_features(self.runtime, &self.mel, pcm)
            .map_err(|e| AsrError::Backend(format!("device log-mel: {e}")))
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
    let fail = |ready: &SyncSender<Result<(), String>>, what: &str, e: &dyn std::fmt::Display| {
        let _ = ready.send(Err(format!("{what}: {e}")));
    };
    let runtime = match WhisperRuntime::open(0, cudakit::Options::default()) {
        Ok(r) => r,
        Err(e) => return fail(&setup.ready, "the CUDA runtime did not open", &e),
    };
    let model = match DeviceModel::new(&runtime, &setup.weights) {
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
    let decode =
        CudaLane::new(&model, shape, &setup.rules, launch).and_then(|l| l.with_alignment(&heads));
    let detect = CudaLane::new(&model, lid_shape, &setup.lid_rules, launch);
    let built = match (decode, detect) {
        (Ok(d), Ok(l)) => lanes(&setup, d, l),
        (Err(e), _) | (_, Err(e)) => Err(format!("the decode lanes did not build: {e}")),
    };
    drive(
        driver,
        setup,
        built,
        CudaFeatures {
            runtime: &runtime,
            mel,
        },
    );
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
