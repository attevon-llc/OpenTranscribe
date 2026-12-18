//! One bidirectional LSTM layer on the device: the input projection plan, then
//! `nlstm_recurrence` per direction, the reverse one on a side stream when the schedule allows.

use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream, CudaView, CudaViewMut, DevicePtrMut};
use cudakit::{Error, Library, Matmul, MatmulCache, Operands, Scale, check_len};
use half::f16;

use super::{DirectionLaunch, LstmRecurrence, Schedule, WeightsIn};
use crate::kernels::NnRuntime;
use crate::reference::lstm::{Direction, GATES, LstmShape, Weights, pack_bias, pack_rows};

/// One layer's parameters on the device, both directions, in packed rows.
#[derive(Debug)]
pub struct BiLstmWeights {
    input: usize,
    hidden: usize,
    /// `[8H, D]` FP16: the forward direction's `W_ih` rows, then the reverse direction's.
    w_ih: CudaSlice<u16>,
    /// `[2, 4H, H]` FP32.
    w_hh: CudaSlice<f32>,
    /// `[2, 4H]` FP32, `b_ih + b_hh`.
    bias: CudaSlice<f32>,
}

impl BiLstmWeights {
    /// Packs and uploads PyTorch-layout parameters of both directions (`weight_ih_l0` and
    /// `..._reverse` and so on). `W_ih` is stored FP16, the projection's operand type; `W_hh` and
    /// the biases stay FP32 as the recurrence uses them.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a tensor that does not match `input` and `hidden`; the
    /// driver's copy error.
    pub fn upload(
        stream: &Arc<CudaStream>,
        input: usize,
        hidden: usize,
        weights: [Weights<'_>; 2],
    ) -> Result<Self, Error> {
        let rows = GATES * hidden;
        let (mut w_ih, mut w_hh, mut bias) = (Vec::new(), Vec::new(), Vec::new());
        for w in weights {
            check_len("lstm weight_ih", rows * input, w.w_ih.len())?;
            check_len("lstm weight_hh", rows * hidden, w.w_hh.len())?;
            check_len("lstm bias_ih", rows, w.b_ih.len())?;
            check_len("lstm bias_hh", rows, w.b_hh.len())?;
            w_ih.extend(
                pack_rows(w.w_ih, hidden, input)
                    .into_iter()
                    .map(|v| f16::from_f32(v).to_bits()),
            );
            w_hh.extend(pack_rows(w.w_hh, hidden, hidden));
            bias.extend(pack_bias(w.b_ih, w.b_hh, hidden));
        }
        Ok(Self {
            input,
            hidden,
            w_ih: stream.clone_htod(&w_ih)?,
            w_hh: stream.clone_htod(&w_hh)?,
            bias: stream.clone_htod(&bias)?,
        })
    }
}

/// The device buffers of one call shape: the projection of both directions and each
/// direction's exchange words.
#[derive(Debug)]
pub struct BiLstmScratch {
    shape: LstmShape,
    schedule: Schedule,
    /// `[batch · steps, 8H]` FP32: forward columns, then reverse columns.
    gates: CudaSlice<f32>,
    state: [CudaSlice<u64>; 2],
}

impl BiLstmScratch {
    /// The call shape.
    #[must_use]
    pub fn shape(&self) -> LstmShape {
        self.shape
    }

    /// The tile schedule.
    #[must_use]
    pub fn schedule(&self) -> &Schedule {
        &self.schedule
    }

    /// The projection `[batch · steps, 8H]` (packed columns, forward then reverse): written by
    /// [`BiLstm::project`], read by [`BiLstm::recur`]; the kernel leg writes it directly.
    pub fn gates_mut(&mut self) -> &mut CudaSlice<f32> {
        &mut self.gates
    }
}

/// The inputs of one call: the layer's weights, the FP16 input `[batch · steps, D]` and the
/// item lengths `[batch]`.
#[derive(Debug, Clone, Copy)]
pub struct BiLstmInputs<'a, 'b> {
    /// [`BiLstmWeights::upload`].
    pub weights: &'a BiLstmWeights,
    /// The word representations (read by [`BiLstm::project`] only).
    pub x: &'a CudaView<'b, u16>,
    /// Valid steps per item, each at most `steps`.
    pub lens: &'a CudaView<'b, u32>,
}

/// The bidirectional layer: the projection plans, the recurrence and the side stream.
#[derive(Debug)]
pub struct BiLstm {
    recurrence: LstmRecurrence,
    plans: MatmulCache,
    side: Arc<CudaStream>,
}

impl BiLstm {
    /// Loads the kernel, prepares cuBLASLt on the runtime's stream and opens the side stream.
    ///
    /// # Errors
    ///
    /// `LstmRecurrence::load`'s; cudakit's error when cuBLASLt cannot be loaded; the driver's
    /// when the stream cannot be created.
    pub fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        runtime.gpu().prepare(Library::CublasLt)?;
        Ok(Self {
            recurrence: LstmRecurrence::load(runtime)?,
            plans: MatmulCache::new(None),
            side: runtime.gpu().context().new_stream()?,
        })
    }

    /// Buffers and the schedule for `shape`, `W_hh` in shared memory when it fits.
    ///
    /// # Errors
    ///
    /// `LstmRecurrence::schedule`'s; the driver's allocation error.
    pub fn scratch(&self, runtime: &NnRuntime, shape: LstmShape) -> Result<BiLstmScratch, Error> {
        self.scratch_with(runtime, shape, &WeightsIn::ORDER)
    }

    /// [`Self::scratch`] restricted to `placements` (the kernel leg forces
    /// [`WeightsIn::Global`] at a width that fits shared memory, to test that path too).
    ///
    /// # Errors
    ///
    /// As [`Self::scratch`].
    pub(crate) fn scratch_with(
        &self,
        runtime: &NnRuntime,
        shape: LstmShape,
        placements: &[WeightsIn],
    ) -> Result<BiLstmScratch, Error> {
        let schedule =
            self.recurrence
                .schedule(runtime, (shape.batch, shape.hidden), placements)?;
        let stream = runtime.stream();
        let rows = shape.batch * shape.steps;
        Ok(BiLstmScratch {
            shape,
            schedule,
            gates: stream.alloc_zeros(rows * 2 * GATES * shape.hidden)?,
            state: [
                stream.alloc_zeros(schedule.state_words().max(1))?,
                stream.alloc_zeros(schedule.state_words().max(1))?,
            ],
        })
    }

    /// Queues the layer: [`Self::project`], then [`Self::recur`].
    ///
    /// # Errors
    ///
    /// As those two.
    pub fn launch(
        &self,
        runtime: &NnRuntime,
        inputs: BiLstmInputs<'_, '_>,
        scratch: &mut BiLstmScratch,
        out: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), Error> {
        self.project(runtime, inputs, scratch)?;
        self.recur(runtime, inputs, scratch, out)
    }

    /// Queues `x · W_ihᵀ` of both directions into the scratch's projection: one plan, FP16
    /// operands `x` `[batch · steps, D]` and `W_ih` `[8H, D]`, FP32 output.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for `x` or weights of another shape; cudakit's matmul error.
    pub fn project(
        &self,
        runtime: &NnRuntime,
        inputs: BiLstmInputs<'_, '_>,
        scratch: &mut BiLstmScratch,
    ) -> Result<(), Error> {
        let BiLstmInputs { weights, x, .. } = inputs;
        let LstmShape {
            batch,
            steps,
            input,
            hidden,
        } = scratch.shape;
        check_len("lstm weights input width", input, weights.input)?;
        check_len("lstm weights hidden width", hidden, weights.hidden)?;
        check_len("lstm x", batch * steps * input, x.len())?;
        if batch * steps == 0 {
            return Ok(());
        }
        let gpu = runtime.gpu();
        let plan = self.plans.plan(
            gpu,
            Matmul::new(batch * steps, 2 * GATES * hidden, input, Operands::F16)
                .transposed(false, true),
        )?;
        gpu.matmul(
            &plan,
            Scale::OVERWRITE,
            x,
            &weights.w_ih,
            &mut scratch.gates,
        )
    }

    /// Queues both directions' recurrences over the scratch's projection into `out`
    /// `[batch · steps, 2H]` FP16 (forward units, then reverse units; zero past each length).
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for `lens`, `out` or weights of another shape; a launch error.
    pub fn recur(
        &self,
        runtime: &NnRuntime,
        inputs: BiLstmInputs<'_, '_>,
        scratch: &mut BiLstmScratch,
        out: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), Error> {
        let BiLstmInputs { weights, lens, .. } = inputs;
        let shape = scratch.shape;
        let (hidden, rows) = (shape.hidden, shape.batch * shape.steps);
        check_len("lstm weights hidden width", hidden, weights.hidden)?;
        check_len("lstm out", rows * 2 * hidden, out.len())?;
        if rows == 0 {
            return Ok(());
        }
        let main = runtime.stream();
        let concurrent = scratch.schedule.concurrent;
        // Both directions write `out`. cudarc orders accesses per allocation, so taking `out` on
        // the side stream would make it wait for the forward launch; the address is taken once
        // on the main stream and its write is recorded there after the join (speakrs does the
        // same, `candidate/lstm.rs`).
        let (out_ptr, out_record) = out.device_ptr_mut(main);
        if concurrent {
            self.side.join(main)?;
        }
        let recurrent = GATES * hidden * hidden;
        for direction in Direction::BOTH {
            let d = direction.index();
            let stream: &Arc<CudaStream> = if concurrent && d == 1 {
                &self.side
            } else {
                main
            };
            let state = &mut scratch.state[d];
            stream.memset_zeros(state)?;
            let (state_ptr, state_record) = state.device_ptr_mut(stream);
            let gates = scratch.gates.slice(d * GATES * hidden..);
            let w_hh = weights.w_hh.slice(d * recurrent..(d + 1) * recurrent);
            let bias = weights
                .bias
                .slice(d * GATES * hidden..(d + 1) * GATES * hidden);
            let launch = DirectionLaunch {
                gates: &gates,
                x_stride: 2 * GATES * hidden,
                weights: &w_hh,
                bias: &bias,
                lens,
                output: out_ptr + (d * hidden * size_of::<u16>()) as u64,
                out_stride: 2 * hidden,
                state: state_ptr,
                direction,
            };
            // SAFETY: `out` holds `[batch · steps, 2H]` (checked above) and lives past the join;
            // this direction writes only its own `H` columns of each row. The state was zeroed
            // on this stream just before and holds `state_words` (allocated by `scratch` from
            // the same schedule); only this direction's launches use it.
            unsafe {
                self.recurrence
                    .launch(stream, shape, &scratch.schedule, launch)
            }?;
            drop(state_record);
        }
        if concurrent {
            main.join(&self.side)?;
        }
        drop(out_record);
        Ok(())
    }
}
