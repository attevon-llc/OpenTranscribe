//! The `nlstm` area on the device: the `nlstm_recurrence` launcher (`LstmRecurrence`), its
//! tile [`Schedule`], and the bidirectional layer around it ([`BiLstm`]). Host reference:
//! [`crate::reference::lstm`].
//!
//! GLiNER's `LstmSeq2SeqEncoder` (gliner 0.2.30) is one bidirectional `torch.nn.LSTM` layer of
//! hidden width `d / 2` over the word representations, with per-item lengths. Per layer:
//!
//! 1. the input projection `x · W_ihᵀ` of both directions: one cuBLASLt `MatmulPlan` with FP16
//!    operands and FP32 output, `W_ih` of both directions stacked in packed rows `[8H, D]`;
//! 2. `nlstm_recurrence` once per direction (a cooperative, persistent launch). The reverse
//!    direction runs on a side stream when both grids fit on the device together
//!    ([`Schedule::concurrent`]), as speakrs runs its BiLSTM (`src/inference/cuda/candidate/
//!    lstm.rs` at `f359ab1`), so the two directions share the GPU instead of queueing.
//!
//! The kernel's work split, hidden-state exchange and numerics are documented on the device code
//! (`engine/kernels/ot-nn-kernels/src/nlstm.rs`).
//!
//! [`HeadRecurrence`] launches the area's second entry, `nlstm_recurrence_head`: one item's
//! forward recurrence with Silero VAD's speech head fused in, FP32 probabilities out, the state
//! carried in and out, for the GPU voice activity scan (`ot-engine-vad`).

mod bilstm;
mod head;
mod schedule;

use cudakit::cudarc::driver::sys::CUfunction_attribute_enum;
use cudakit::cudarc::driver::{CudaFunction, CudaStream, CudaView, LaunchConfig, PushKernelArg};
use cudakit::{Error, check_len};
use ot_whisper::kernels::launch::u32_of;

use super::{NnKernels, NnRuntime};
use crate::reference::lstm::{Direction, GATES, LstmShape};

pub use bilstm::{BiLstm, BiLstmInputs, BiLstmScratch, BiLstmWeights};
pub use head::{HeadRecurrence, HeadRun, HeadWeights};
pub use schedule::{Schedule, WeightsIn};

/// The `nlstm` entry points the host looks up.
pub(crate) const ENTRIES: &[&str] = &[RECURRENCE, head::RECURRENCE_HEAD];

const RECURRENCE: &str = "nlstm_recurrence";

/// Threads per block, the kernel's `THREADS`.
pub(crate) const THREADS: u32 = 128;
/// Hidden units per block, the kernel's `UNITS`: a launch has `hidden / UNITS` blocks per tile.
pub(crate) const UNITS: usize = 4;
/// Most items per batch tile, the kernel's `TILE_ROWS`.
pub(crate) const TILE_ROWS: usize = 32;

/// `nlstm_recurrence`, loaded, with the device's shared-memory limit.
#[derive(Debug)]
pub(crate) struct LstmRecurrence {
    function: CudaFunction,
    max_shared: usize,
}

/// The device inputs of one direction's launches (the kernel's documented arguments).
#[derive(Debug, Clone, Copy)]
pub(crate) struct DirectionLaunch<'a, 'b> {
    /// The projection from this direction's first column; rows `x_stride` apart.
    pub gates: &'a CudaView<'b, f32>,
    /// The row stride of `gates`.
    pub x_stride: usize,
    /// `W_hh` `[4H, H]` in packed rows.
    pub weights: &'a CudaView<'b, f32>,
    /// `b_ih + b_hh` `[4H]` in packed order.
    pub bias: &'a CudaView<'b, f32>,
    /// `[batch]` lengths.
    pub lens: &'a CudaView<'b, u32>,
    /// The device address of this direction's first output column (FP16).
    pub output: u64,
    /// The row stride of the output.
    pub out_stride: usize,
    /// The device address of this direction's zeroed state words ([`Schedule::state_words`]).
    pub state: u64,
    /// The direction.
    pub direction: Direction,
}

impl LstmRecurrence {
    /// Loads the entry and lets it use the device's whole opt-in shared memory per block.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device; the
    /// driver's when the attribute cannot be read or set.
    pub(crate) fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(NnKernels::Lstm)?;
        let function = kernels.function(RECURRENCE)?;
        let optin = runtime.gpu().context().attribute(
            cudakit::cudarc::driver::sys::CUdevice_attribute::CU_DEVICE_ATTRIBUTE_MAX_SHARED_MEMORY_PER_BLOCK_OPTIN,
        )?;
        let static_bytes = function
            .get_attribute(CUfunction_attribute_enum::CU_FUNC_ATTRIBUTE_SHARED_SIZE_BYTES)?;
        let max_shared = usize::try_from(optin.saturating_sub(static_bytes)).unwrap_or(0);
        function.set_attribute(
            CUfunction_attribute_enum::CU_FUNC_ATTRIBUTE_MAX_DYNAMIC_SHARED_SIZE_BYTES,
            i32::try_from(max_shared).unwrap_or(i32::MAX),
        )?;
        Ok(Self {
            function,
            max_shared,
        })
    }

    /// The tile schedule of `batch` items at `hidden` on this device, for the first of
    /// `placements` that fits: the smallest tile whose two directions' grids fit together, else
    /// sequential directions in the fewest launches.
    ///
    /// # Errors
    ///
    /// [`Error::Unsupported`] for a width that is not a positive multiple of [`UNITS`] or whose
    /// grid the device cannot hold; the driver's error from the occupancy query.
    pub(crate) fn schedule(
        &self,
        runtime: &NnRuntime,
        (batch, hidden): (usize, usize),
        placements: &[WeightsIn],
    ) -> Result<Schedule, Error> {
        let gpu = runtime.gpu();
        Schedule::plan((batch, hidden), placements, self.max_shared, |bytes| {
            Ok((
                gpu.cooperative_capacity(&self.function, THREADS, bytes)?,
                gpu.concurrent_cooperative_capacity(&self.function, THREADS, bytes)?,
            ))
        })
    }

    /// Queues one direction's cooperative launches on `stream`.
    ///
    /// # Safety
    ///
    /// `launch.output` must address `[batch, steps, out_stride]` FP16 values from this
    /// direction's first column, and `launch.state` [`Schedule::state_words`] zeroed `u64`
    /// words, both valid until the launches finish and written by nothing else meanwhile.
    pub(crate) unsafe fn launch(
        &self,
        stream: &CudaStream,
        shape: LstmShape,
        schedule: &Schedule,
        launch: DirectionLaunch<'_, '_>,
    ) -> Result<(), Error> {
        let LstmShape {
            batch,
            steps,
            hidden,
            ..
        } = shape;
        check_len("nlstm lens", batch, launch.lens.len())?;
        check_len(
            "nlstm weights",
            GATES * hidden * hidden,
            launch.weights.len(),
        )?;
        check_len("nlstm bias", GATES * hidden, launch.bias.len())?;
        if batch == 0 || steps == 0 {
            return Ok(());
        }
        // The last row of the last item ends `4H` columns after its start.
        let needed = (batch * steps - 1) * launch.x_stride + GATES * hidden;
        if launch.gates.len() < needed {
            return Err(Error::BufferLength {
                context: "nlstm gates",
                expected: needed,
                actual: launch.gates.len(),
            });
        }
        if launch.x_stride < GATES * hidden || launch.out_stride < hidden {
            return Err(Error::Unsupported {
                context: "nlstm strides",
                reason: format!(
                    "x_stride {} < {} or out_stride {} < {hidden}",
                    launch.x_stride,
                    GATES * hidden,
                    launch.out_stride
                ),
            });
        }
        let context = "nlstm_recurrence";
        let lens = [
            launch.gates.len() as u64,
            launch.weights.len() as u64,
            launch.bias.len() as u64,
            launch.lens.len() as u64,
        ];
        let scalars = [
            u32_of(context, batch)?,
            u32_of(context, steps)?,
            u32_of(context, hidden)?,
            u32_of(context, launch.x_stride)?,
            u32_of(context, launch.out_stride)?,
            u32_of(context, launch.direction.index())?,
        ];
        let (tile_rows, flag_base) = (u32_of(context, schedule.tile_rows)?, 0u32);
        let weights_shared = u32::from(schedule.weights == WeightsIn::Shared);
        for (first, tiles) in schedule.launches() {
            let first = u32_of(context, first)?;
            let mut builder = stream.launch_builder(&self.function);
            builder
                .arg(launch.gates)
                .arg(&lens[0])
                .arg(launch.weights)
                .arg(&lens[1])
                .arg(launch.bias)
                .arg(&lens[2])
                .arg(launch.lens)
                .arg(&lens[3])
                .arg(&launch.output)
                .arg(&launch.state);
            for scalar in &scalars {
                builder.arg(scalar);
            }
            builder
                .arg(&first)
                .arg(&tile_rows)
                .arg(&flag_base)
                .arg(&weights_shared);
            let config = LaunchConfig {
                grid_dim: (u32_of(context, hidden / UNITS)?, u32_of(context, tiles)?, 1),
                block_dim: (THREADS, 1, 1),
                shared_mem_bytes: u32_of(context, schedule.shared_bytes)?,
            };
            // SAFETY: the arguments follow `nlstm_recurrence`'s PTX signature (pointer and u64
            // length per slice, the output and state addresses, then ten u32 scalars). The
            // views hold what the kernel indexes (checked above); the caller guarantees the
            // output and the zeroed state words. Each tile owns its own state words, so a
            // flag base of 0 after the zeroing never matches a stale word. The launch is
            // cooperative and the schedule keeps every block that may run at once within the
            // device's resident capacity, which the kernel's cross-block waits need.
            unsafe { builder.launch_cooperative(config) }?;
        }
        Ok(())
    }
}
