//! Whisper on a shared card: one VRAM accounting, leases before allocations, and a load that
//! leaves nothing behind when it fails.
//!
//! Every model in the engine (Whisper, diarization, the encoders, spaCy, the reranker) is loaded
//! once per card and leases what it allocates from the engine's one governor
//! (`ot-engine-gpu`'s `EvictingGovernor`), which the model registry evicts against. This crate
//! depends on no engine crate, so it asks for memory through [`Leases`]; the engine
//! implements it over `Governor::lease_workspace` for the model's id.
//!
//! - **Weights** are leased by the registry before [`weights_bytes`] are uploaded.
//! - **A lane** leases its parts ([`LaneFootprint`]: lane state, encoder batch class, replay
//!   rows) before it allocates them, through [`lease_lane`]. A refused lease or an allocation
//!   that runs out of memory makes the lane take half the groups and try once more; a second
//!   failure is the caller's.
//! - **A load** runs as a backfill job through the stages of [`LoadStage`], in order; the first
//!   failing stage ends it and everything the steps hold (buffers, graphs, leases) is dropped
//!   before the error returns, so a failed load leaves no lease.

use std::fmt;

use crate::cuda::DeviceError;
use crate::cuda::footprint::LaneFootprint;
use crate::lane::state::LaneShape;
use crate::layout::tensor_shapes;
use crate::manifest::Dims;
use crate::mel::device::{DeviceMel, PAGE_SAMPLES, features_len};

/// What a lease pays for.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum LeasePart {
    /// Model weights.
    Weights,
    /// A lane's state, decoder scratch and cross K/V slots.
    Lane,
    /// The encoder's scratch for its batch class, and the device front end.
    Encoder,
    /// A lane's alignment buffers: its decoding rows' capture and its alignment passes'.
    Replay,
}

/// Why a lease was refused: the governor's own words.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{part:?} lease of {bytes} bytes refused: {reason}")]
pub struct Refused {
    /// What was asked for.
    pub part: LeasePart,
    /// Bytes asked for.
    pub bytes: u64,
    /// Why.
    pub reason: String,
}

/// Where a model leases device memory.
pub trait Leases {
    /// A grant; dropping it gives the memory back.
    type Lease;

    /// Lease `bytes` for `part`.
    ///
    /// # Errors
    ///
    /// [`Refused`] when the budget or the device cannot hold them.
    fn lease(&self, part: LeasePart, bytes: u64) -> Result<Self::Lease, Refused>;
}

/// How building a lane in leased memory failed.
#[derive(Debug)]
pub enum Build<E> {
    /// An allocation ran out of device memory: the governor's books were wrong or another
    /// process took memory. Handled like a refused lease.
    OutOfMemory,
    /// Anything else, returned as it is.
    Failed(E),
}

impl From<DeviceError> for Build<DeviceError> {
    fn from(e: DeviceError) -> Self {
        if e.is_out_of_memory() {
            Self::OutOfMemory
        } else {
            Self::Failed(e)
        }
    }
}

/// A lane built in leased memory.
pub struct LeasedLane<X, L> {
    /// The lane.
    pub lane: X,
    /// Its shape: the one asked for, or the smaller one the retry took.
    pub shape: LaneShape,
    /// Its leases, held as long as the lane.
    pub leases: Vec<L>,
}

impl<X, L> fmt::Debug for LeasedLane<X, L> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("LeasedLane")
            .field("shape", &self.shape)
            .field("leases", &self.leases.len())
            .finish_non_exhaustive()
    }
}

/// Why no lane was built, after the one retry.
#[derive(Debug, thiserror::Error)]
pub enum LaneLeaseError<E: fmt::Display> {
    /// The governor refused a part at the last shape tried.
    #[error("a lane of {groups} groups: {source}")]
    Refused {
        /// Groups of the last shape tried.
        groups: usize,
        /// The refusal.
        source: Refused,
    },
    /// The last shape tried ran out of device memory while it allocated.
    #[error("a lane of {groups} groups ran out of device memory")]
    OutOfMemory {
        /// Groups of the last shape tried.
        groups: usize,
    },
    /// The footprint could not be computed.
    #[error(transparent)]
    Footprint(DeviceError),
    /// The build failed for another reason.
    #[error("{0}")]
    Failed(E),
}

/// `shape` with `groups` groups (at least one), and the replay rows such a lane needs.
#[must_use]
pub fn with_groups(shape: &LaneShape, groups: usize) -> LaneShape {
    let mut sized = *shape;
    sized.groups = groups.max(1);
    if shape.replay_rows > 0 {
        sized.replay_rows = sized.replay_rows_needed();
    }
    sized
}

/// The shape a refused lane retries with: half the groups (at least one), and the replay rows
/// such a lane needs.
#[must_use]
pub fn shrink(shape: &LaneShape) -> LaneShape {
    with_groups(shape, shape.groups / 2)
}

/// Leases every part of a lane of `wanted` (by `footprint`) and builds it with `build`. A refused
/// lease or an out-of-memory build gives the leases back and retries once at [`shrink`]; a lane
/// of one group has nothing to shrink and fails at once. On any error no lease stays held.
///
/// # Errors
///
/// [`LaneLeaseError`] after the retry.
pub fn lease_lane<L: Leases, X, E: fmt::Display>(
    leases: &L,
    wanted: LaneShape,
    footprint: impl Fn(&LaneShape) -> Result<LaneFootprint, DeviceError>,
    mut build: impl FnMut(LaneShape) -> Result<X, Build<E>>,
) -> Result<LeasedLane<X, L::Lease>, LaneLeaseError<E>> {
    let mut shape = wanted;
    let mut retried = false;
    loop {
        let error = match attempt(leases, &shape, &footprint, &mut build) {
            Ok(leased) => return Ok(leased),
            Err(e) => e,
        };
        let retry = matches!(
            error,
            LaneLeaseError::Refused { .. } | LaneLeaseError::OutOfMemory { .. }
        );
        if !retry || retried || shape.groups <= 1 {
            return Err(error);
        }
        shape = shrink(&shape);
        retried = true;
    }
}

fn attempt<L: Leases, X, E: fmt::Display>(
    leases: &L,
    shape: &LaneShape,
    footprint: &impl Fn(&LaneShape) -> Result<LaneFootprint, DeviceError>,
    build: &mut impl FnMut(LaneShape) -> Result<X, Build<E>>,
) -> Result<LeasedLane<X, L::Lease>, LaneLeaseError<E>> {
    let groups = shape.groups;
    let parts = footprint(shape).map_err(LaneLeaseError::Footprint)?;
    let mut held = Vec::with_capacity(3);
    for (part, bytes) in [
        (LeasePart::Lane, parts.lane),
        (LeasePart::Encoder, parts.encoder),
        (LeasePart::Replay, parts.replay),
    ] {
        if bytes == 0 {
            continue;
        }
        held.push(
            leases
                .lease(part, bytes)
                .map_err(|source| LaneLeaseError::Refused { groups, source })?,
        );
    }
    match build(*shape) {
        Ok(lane) => Ok(LeasedLane {
            lane,
            shape: *shape,
            leases: held,
        }),
        Err(Build::OutOfMemory) => Err(LaneLeaseError::OutOfMemory { groups }),
        Err(Build::Failed(e)) => Err(LaneLeaseError::Failed(e)),
    }
}

/// Device bytes of a model's FP16 weights: every tensor of the exported layout, as
/// `cuda::weights::DeviceWeights::upload` allocates them.
#[must_use]
pub fn weights_bytes(dims: &Dims) -> u64 {
    tensor_shapes(dims)
        .iter()
        .map(|(_, shape)| shape.iter().product::<usize>() as u64 * 2)
        .sum()
}

/// Device bytes one batch of `mel_batch` host windows takes in the device log-mel
/// (`mel::device::host_features`): its scratch, the PCM pages it uploads and the features it
/// writes.
#[must_use]
pub fn mel_bytes(n_mels: usize, mel_batch: usize) -> u64 {
    let windows = mel_batch.max(1);
    DeviceMel::scratch_bytes(windows, n_mels)
        + (windows * PAGE_SAMPLES * 2) as u64
        + (features_len(windows, n_mels) * 2) as u64
}

/// Device bytes a served model keeps while it is resident: its weights, the decode lane (with
/// the device front end when `device_input`), the detection lane (host input) and a device
/// log-mel batch of `mel_batch` windows. The registry leases this much before the model loads,
/// so eviction makes room for all of it, not only the weights.
///
/// # Errors
///
/// [`DeviceError::Shape`] for a lane size that overflows.
pub fn resident_bytes(
    dims: &Dims,
    (decode, detect): (&LaneShape, &LaneShape),
    device_input: bool,
    mel_batch: usize,
) -> Result<u64, DeviceError> {
    Ok(weights_bytes(dims)
        + LaneFootprint::of(dims, decode, device_input)?.total()
        + LaneFootprint::of(dims, detect, false)?.total()
        + mel_bytes(dims.num_mel_bins, mel_batch))
}

/// The decode lane a resident model is loaded with in `room` bytes, and its [`resident_bytes`]:
/// the most groups, from `wanted`'s down to one ([`with_groups`]), whose resident model fits.
/// The lane is built at that shape, so it never holds more windows than it leased for. `None`
/// when a lane of one group does not fit either.
///
/// The decode lane's KV cache and cross K/V slots grow with groups × decoder layers, so a model
/// with 32 decoder layers (large-v1/v2/v3) needs about eight times turbo's lane per group.
///
/// # Errors
///
/// [`DeviceError::Shape`] for a lane size that overflows.
pub fn fit_lane(
    dims: &Dims,
    (wanted, detect): (&LaneShape, &LaneShape),
    device_input: bool,
    mel_batch: usize,
    room: u64,
) -> Result<Option<(LaneShape, u64)>, DeviceError> {
    for groups in (1..=wanted.groups.max(1)).rev() {
        let shape = with_groups(wanted, groups);
        let bytes = resident_bytes(dims, (&shape, detect), device_input, mel_batch)?;
        if bytes <= room {
            return Ok(Some((shape, bytes)));
        }
    }
    Ok(None)
}

/// The stages of a load, in order.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum LoadStage {
    /// Map the weights and upload them into the leased memory.
    Upload,
    /// Load the persisted GEMM algorithms, or tune and persist them.
    Tune,
    /// One eager run, so every product is planned and every lazy setup done.
    Eager,
    /// Capture the step graphs.
    Capture,
    /// Decode a short golden clip and compare its tokens.
    Golden,
}

impl LoadStage {
    /// Every stage, in order.
    pub const ALL: [Self; 5] = [
        Self::Upload,
        Self::Tune,
        Self::Eager,
        Self::Capture,
        Self::Golden,
    ];
}

/// What a load runs: one call per stage, then the ready model.
pub trait LoadSteps {
    /// The loaded model.
    type Ready;

    /// Runs `stage`.
    ///
    /// # Errors
    ///
    /// Why the stage failed.
    fn run(&mut self, stage: LoadStage) -> Result<(), String>;

    /// The model, after every stage ran.
    fn ready(self) -> Self::Ready;
}

/// A load that failed, at its stage.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("loading failed at {stage:?}: {reason}")]
pub struct LoadFailed {
    /// The stage.
    pub stage: LoadStage,
    /// Why.
    pub reason: String,
}

/// Runs every [`LoadStage`] in order. On the first failure `steps` is dropped, with every
/// buffer, graph and lease it holds, before the error returns.
///
/// # Errors
///
/// [`LoadFailed`] at the first failing stage.
pub fn load<S: LoadSteps>(mut steps: S) -> Result<S::Ready, LoadFailed> {
    for stage in LoadStage::ALL {
        if let Err(reason) = steps.run(stage) {
            drop(steps);
            return Err(LoadFailed { stage, reason });
        }
    }
    Ok(steps.ready())
}
