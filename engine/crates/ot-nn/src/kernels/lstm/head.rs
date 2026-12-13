//! `nlstm_recurrence_head` on the device: one item's forward recurrence from a carried state, a
//! speech probability per step in FP32 (Silero VAD's LSTM and head). Host reference:
//! [`crate::reference::lstm_head`]; device code and numerics:
//! `engine/kernels/ot-nn-kernels/src/nlstm/head.rs`.
//!
//! [`HeadRecurrence::run`] is safe: it checks every length, zeroes the exchange words on the
//! stream before the launch, and the borrow rules keep the state it reads and the state it writes
//! apart. A long scan chains runs: the state one run writes is the state the next one reads, and
//! the probabilities are the bits of one run over all the steps.

use std::sync::Arc;

use cudakit::cudarc::driver::{
    CudaFunction, CudaSlice, CudaStream, CudaView, CudaViewMut, DevicePtrMut, LaunchConfig,
    PushKernelArg,
};
use cudakit::{Error, check_len};
use ot_whisper::kernels::launch::u32_of;

use super::{THREADS, UNITS};
use crate::kernels::{NnKernels, NnRuntime};
use crate::reference::lstm::GATES;

/// The entry point.
pub(super) const RECURRENCE_HEAD: &str = "nlstm_recurrence_head";

/// Dynamic shared memory of one block at `hidden`: its `16 × hidden` recurrent weights, the two
/// rows of the hidden tile and the `2 × 16` recurrent sums, FP32.
#[must_use]
pub const fn head_shared_bytes(hidden: usize) -> usize {
    4 * (4 * UNITS * hidden + 2 * hidden + 2 * 4 * UNITS)
}

/// The recurrence's weights on the device: `W_hh` in packed rows and the speech head.
#[derive(Debug)]
pub struct HeadWeights {
    hidden: usize,
    /// `[4H, H]` FP32, packed rows (`unit · 4 + gate`).
    w_hh: CudaSlice<f32>,
    /// `[H]` FP32.
    head: CudaSlice<f32>,
    head_bias: f32,
}

impl HeadWeights {
    /// Uploads `w_hh` (`[4H, H]`, already in packed rows) and the head (`[H]` and its bias).
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for tensors of another width; the driver's copy error.
    pub fn upload(
        stream: &Arc<CudaStream>,
        hidden: usize,
        w_hh: &[f32],
        head: &[f32],
        head_bias: f32,
    ) -> Result<Self, Error> {
        check_len("nlstm head W_hh", GATES * hidden * hidden, w_hh.len())?;
        check_len("nlstm head weights", hidden, head.len())?;
        Ok(Self {
            hidden,
            w_hh: stream.clone_htod(w_hh)?,
            head: stream.clone_htod(head)?,
            head_bias,
        })
    }

    /// The hidden width.
    #[must_use]
    pub fn hidden(&self) -> usize {
        self.hidden
    }
}

/// The device buffers of one run, besides the weights.
#[derive(Debug)]
pub struct HeadRun<'a, 'b> {
    /// `[steps, 4H]` input gates with `b_ih + b_hh` added, packed columns; may hold more rows.
    pub gates: &'a CudaView<'b, f32>,
    /// Steps to run, at least 1.
    pub steps: usize,
    /// `[2H]`: the state to start from, `h` then `c`.
    pub state_in: &'a CudaView<'b, f32>,
    /// `[2H]`: the state after the last step.
    pub state_out: &'a mut CudaViewMut<'b, f32>,
    /// At least `steps` probabilities; the first `steps` are written.
    pub probs: &'a mut CudaViewMut<'b, f32>,
}

/// `nlstm_recurrence_head`, loaded, checked to fit one width's grid, with its exchange words.
#[derive(Debug)]
pub struct HeadRecurrence {
    function: CudaFunction,
    hidden: usize,
    exchange: CudaSlice<u64>,
}

impl HeadRecurrence {
    /// Loads the entry for width `hidden` and checks that its `hidden / 4` blocks stay resident
    /// together, as the kernel's cross-block waits need.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device;
    /// [`Error::Unsupported`] for a width that is not a positive multiple of 4, whose staged rows
    /// exceed the shared memory of a block, or whose grid the device cannot keep resident; the
    /// driver's error otherwise.
    pub fn load(runtime: &NnRuntime, hidden: usize) -> Result<Self, Error> {
        if hidden == 0 || !hidden.is_multiple_of(UNITS) {
            return Err(Error::Unsupported {
                context: "nlstm head hidden width",
                reason: format!("{hidden} is not a positive multiple of {UNITS}"),
            });
        }
        let kernels = runtime.load_embedded(NnKernels::Lstm)?;
        let function = kernels.function(RECURRENCE_HEAD)?;
        let bytes = head_shared_bytes(hidden);
        if bytes > 48 * 1024 {
            return Err(Error::Unsupported {
                context: "nlstm head hidden width",
                reason: format!("{bytes} bytes of shared memory per block is above 48 KiB"),
            });
        }
        let capacity = runtime
            .gpu()
            .cooperative_capacity(&function, THREADS, bytes)?;
        let blocks = hidden / UNITS;
        if capacity < blocks {
            return Err(Error::Unsupported {
                context: "nlstm head grid",
                reason: format!("{blocks} blocks, the device keeps {capacity} resident"),
            });
        }
        Ok(Self {
            function,
            hidden,
            exchange: runtime.stream().alloc_zeros(2 * hidden)?,
        })
    }

    /// Queues one run on `stream`: `run.steps` steps from `run.state_in`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for weights of another width or buffers too short;
    /// [`Error::Unsupported`] for zero steps (nothing would write `state_out`); a launch error.
    pub fn run(
        &mut self,
        stream: &Arc<CudaStream>,
        weights: &HeadWeights,
        run: HeadRun<'_, '_>,
    ) -> Result<(), Error> {
        let hidden = self.hidden;
        let HeadRun {
            gates,
            steps,
            state_in,
            state_out,
            probs,
        } = run;
        check_len("nlstm head weights width", hidden, weights.hidden)?;
        check_len("nlstm head state_in", 2 * hidden, state_in.len())?;
        check_len("nlstm head state_out", 2 * hidden, state_out.len())?;
        if steps == 0 {
            return Err(Error::Unsupported {
                context: "nlstm head steps",
                reason: "a run needs at least one step".into(),
            });
        }
        let need = |context, expected: usize, actual: usize| {
            if actual < expected {
                return Err(Error::BufferLength {
                    context,
                    expected,
                    actual,
                });
            }
            Ok(())
        };
        need("nlstm head gates", steps * GATES * hidden, gates.len())?;
        need("nlstm head probs", steps, probs.len())?;
        let context = "nlstm_recurrence_head";
        let lens = [
            gates.len() as u64,
            weights.w_hh.len() as u64,
            weights.head.len() as u64,
            state_in.len() as u64,
        ];
        let (steps_u, hidden_u, flag_base) =
            (u32_of(context, steps)?, u32_of(context, hidden)?, 0u32);
        stream.memset_zeros(&mut self.exchange)?;
        let (out_ptr, out_record) = state_out.device_ptr_mut(stream);
        let (probs_ptr, probs_record) = probs.device_ptr_mut(stream);
        let (exchange_ptr, exchange_record) = self.exchange.device_ptr_mut(stream);
        let mut builder = stream.launch_builder(&self.function);
        builder
            .arg(gates)
            .arg(&lens[0])
            .arg(&weights.w_hh)
            .arg(&lens[1])
            .arg(&weights.head)
            .arg(&lens[2])
            .arg(state_in)
            .arg(&lens[3])
            .arg(&out_ptr)
            .arg(&probs_ptr)
            .arg(&exchange_ptr)
            .arg(&weights.head_bias)
            .arg(&steps_u)
            .arg(&hidden_u)
            .arg(&flag_base);
        let config = LaunchConfig {
            grid_dim: (u32_of(context, hidden / UNITS)?, 1, 1),
            block_dim: (THREADS, 1, 1),
            shared_mem_bytes: u32_of(context, head_shared_bytes(hidden))?,
        };
        // SAFETY: the arguments follow `nlstm_recurrence_head`'s PTX signature (pointer and u64
        // length per slice, the three written addresses, then the f32 bias and three u32
        // scalars). The gates hold `steps` rows of `4H`, the weights and states `hidden` (all
        // checked above); `state_out` holds `2H` and `probs` at least `steps`, and `&mut`
        // borrows keep them apart from every buffer the launch reads. The exchange words were
        // zeroed on this stream just before, so flag base 0 matches no stale word. `load`
        // checked that the `hidden / 4` blocks of the cooperative launch stay resident together,
        // which the kernel's cross-block waits need.
        unsafe { builder.launch_cooperative(config) }?;
        drop((out_record, probs_record, exchange_record));
        Ok(())
    }
}
