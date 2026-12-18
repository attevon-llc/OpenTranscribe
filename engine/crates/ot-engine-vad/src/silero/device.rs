//! Silero v6 on a CUDA card (`[vad] device = "cuda"`; `docs/design/v080_gpu_silero_vad_plan.md`,
//! section 4). The CPU keeps the windowing and the STFT (a real FFT, about 1.5 µs per window);
//! the card runs the rest:
//!
//! 1. the four convolutions as dense per-window products ([`super::dense`]) on cuBLASLt with the
//!    bias and ReLU in the epilogue (`Epilogue::ReluBias`), FP32 operands and FP32 compute
//!    (`Operands::F32(Math::Fp32)`, never TF32), so they differ from the CPU port by FP32
//!    rounding only;
//! 2. the LSTM input gates as one more product with `b_ih + b_hh` in its epilogue
//!    (`Epilogue::Bias`), written in the packed unit-major columns the recurrence reads;
//! 3. the recurrence and the speech head in one cooperative launch of `nlstm_recurrence_head`
//!    (`ot_nn::kernels::lstm::HeadRecurrence`): FP32 probabilities, the state carried in and out.
//!
//! **Fixed shape.** A push runs in chunks of exactly [`CHUNK_ROWS`] windows; a short chunk leaves
//! the rows past its windows as they were and the recurrence never reads them. Every product
//! therefore has one shape and one cuBLASLt algorithm, and a window's sums do not depend on how
//! many windows share its call or on where a push was split. Chunks chain through the device
//! state (the K3 change), so a long push is the bits of one long launch.
//!
//! **Sharing.** One [`SileroCuda`] per engine holds the weights, the buffers and the plans
//! behind a mutex; each scan holds a cheap [`SileroGpu`] with its own state and context, uploads
//! them with its windows and reads them back after. A scan is a few milliseconds of GPU per audio
//! hour (unmeasured; the plan's P2), so scans queue on the mutex briefly.
//!
//! **Memory.** [`SileroCuda::device_bytes`]: the weights (about 1.9 MB), the activations of one
//! chunk (about 15 MB) and cuBLASLt's workspace (32 MiB, `cudakit::MATMUL_WORKSPACE_BYTES`),
//! below the [`DEVICE_LEASE_BYTES`] the engine leases for it.

use std::path::Path;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

#[cfg(test)]
use cudakit::MATMUL_WORKSPACE_BYTES;
use cudakit::cudarc::driver::CudaSlice;
use cudakit::{Epilogue, Library, Math, Matmul, MatmulCache, MatmulPlan, Operands, Options, Scale};
use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::lstm::{HeadRecurrence, HeadRun, HeadWeights};

use super::dense::DenseSilero;
use super::stft::Stft;
use super::{BINS, CONTEXT, FRAME, GATES, HIDDEN, INPUT, STFT_FRAMES, Weights, fill_windows};
use crate::error::VadError;
use crate::model::VadModel;

/// Windows per device chunk: every product runs at this many rows.
pub const CHUNK_ROWS: usize = 2048;

/// What the engine leases for one device model through its VRAM governor: above
/// `SileroCuda::device_bytes` with room for the module and the plans.
pub const DEVICE_LEASE_BYTES: u64 = 64 << 20;

/// The STFT magnitudes of one window, the first product's input width.
const STFT_WIDTH: usize = STFT_FRAMES * BINS;

fn device_err(what: &str) -> impl Fn(cudakit::Error) -> VadError + '_ {
    move |e| VadError::Device(format!("{what}: {e}"))
}

fn driver_err(what: &str) -> impl Fn(cudakit::cudarc::driver::DriverError) -> VadError + '_ {
    move |e| VadError::Device(format!("{what}: {e}"))
}

/// One product of the encoder on the device.
#[derive(Debug)]
struct Layer {
    plan: Arc<MatmulPlan>,
    weight: CudaSlice<f32>,
    bias: CudaSlice<f32>,
}

/// The device side: buffers, plans and kernels, used under [`SileroCuda`]'s mutex.
#[derive(Debug)]
struct SileroDevice {
    runtime: NnRuntime,
    /// The four convolutions (`ReluBias`), then the input gates (`Bias`).
    layers: Vec<Layer>,
    /// `[CHUNK_ROWS, width]` per product boundary: the STFT input, each product's output.
    acts: Vec<CudaSlice<f32>>,
    recurrence: HeadRecurrence,
    head: HeadWeights,
    probs: CudaSlice<f32>,
    /// Two `[2 · HIDDEN]` states the chunks alternate between.
    states: [CudaSlice<f32>; 2],
}

impl SileroDevice {
    fn open(runtime: NnRuntime, dense: &DenseSilero) -> Result<Self, VadError> {
        runtime
            .gpu()
            .prepare(Library::CublasLt)
            .map_err(device_err("cuBLASLt"))?;
        let stream = Arc::clone(runtime.gpu().stream());
        let plans = MatmulCache::new(None);
        let product = |inputs: usize, weight: &[f32], bias: &[f32], epilogue: Epilogue| {
            let spec = Matmul::linear(CHUNK_ROWS, bias.len(), inputs, Operands::F32(Math::Fp32))
                .with_epilogue(epilogue);
            Ok::<_, VadError>(Layer {
                plan: plans
                    .plan(runtime.gpu(), spec)
                    .map_err(device_err("product plan"))?,
                weight: stream.clone_htod(weight).map_err(driver_err("weights"))?,
                bias: stream.clone_htod(bias).map_err(driver_err("weights"))?,
            })
        };
        let mut layers = Vec::with_capacity(5);
        let mut widths = vec![STFT_WIDTH];
        for conv in &dense.convs {
            layers.push(product(
                conv.inputs,
                &conv.weight,
                &conv.bias,
                Epilogue::ReluBias,
            )?);
            widths.push(conv.outputs);
        }
        layers.push(product(
            HIDDEN,
            &dense.input_gates,
            &dense.gate_bias,
            Epilogue::Bias,
        )?);
        widths.push(GATES);
        let acts = widths
            .iter()
            .map(|w| stream.alloc_zeros(CHUNK_ROWS * w))
            .collect::<Result<_, _>>()
            .map_err(driver_err("activations"))?;
        let recurrence =
            HeadRecurrence::load(&runtime, HIDDEN).map_err(device_err("nlstm_recurrence_head"))?;
        let head = HeadWeights::upload(
            &stream,
            HIDDEN,
            &dense.recurrent,
            &dense.head,
            dense.head_bias,
        )
        .map_err(device_err("recurrent weights"))?;
        let state = || stream.alloc_zeros(2 * HIDDEN).map_err(driver_err("state"));
        Ok(Self {
            layers,
            acts,
            recurrence,
            head,
            probs: stream
                .alloc_zeros(CHUNK_ROWS)
                .map_err(driver_err("probs"))?,
            states: [state()?, state()?],
            runtime,
        })
    }

    /// The probabilities of `rows` windows from their STFT magnitudes, carrying `state`
    /// (`h` then `c`) through; appended to `probs`.
    fn run(
        &mut self,
        stft: &[f32],
        state: &mut [f32],
        probs: &mut Vec<f32>,
    ) -> Result<(), VadError> {
        let rows = stft.len() / STFT_WIDTH;
        if rows == 0 {
            return Ok(());
        }
        let gpu = self.runtime.gpu();
        let stream = Arc::clone(gpu.stream());
        stream
            .memcpy_htod(state, &mut self.states[0])
            .map_err(driver_err("state upload"))?;
        let mut current = 0;
        let mut chunk = vec![0.0; CHUNK_ROWS];
        for windows in stft.chunks(CHUNK_ROWS * STFT_WIDTH) {
            let n = windows.len() / STFT_WIDTH;
            stream
                .memcpy_htod(windows, &mut self.acts[0].slice_mut(..windows.len()))
                .map_err(driver_err("STFT upload"))?;
            for (i, layer) in self.layers.iter().enumerate() {
                let (done, rest) = self.acts.split_at_mut(i + 1);
                gpu.matmul_bias(
                    &layer.plan,
                    Scale::OVERWRITE,
                    &done[i],
                    &layer.weight,
                    &layer.bias,
                    &mut rest[0],
                )
                .map_err(device_err("encoder product"))?;
            }
            let (first, second) = self.states.split_at_mut(1);
            let (from, to) = if current == 0 {
                (&first[0], &mut second[0])
            } else {
                (&second[0], &mut first[0])
            };
            let gates = self.acts[self.layers.len()].slice(..);
            self.recurrence
                .run(
                    &stream,
                    &self.head,
                    HeadRun {
                        gates: &gates,
                        steps: n,
                        state_in: &from.slice(..),
                        state_out: &mut to.slice_mut(..),
                        probs: &mut self.probs.slice_mut(..),
                    },
                )
                .map_err(device_err("recurrence"))?;
            current = 1 - current;
            stream
                .memcpy_dtoh(&self.probs.slice(..n), &mut chunk[..n])
                .map_err(driver_err("probability download"))?;
            stream.synchronize().map_err(driver_err("scan"))?;
            probs.extend_from_slice(&chunk[..n]);
        }
        stream
            .memcpy_dtoh(&self.states[current], state)
            .map_err(driver_err("state download"))?;
        stream.synchronize().map_err(driver_err("scan"))
    }
}

/// The engine's one device copy of Silero v6: the host STFT and the device model.
pub struct SileroCuda {
    stft: Stft,
    device: Mutex<SileroDevice>,
}

impl std::fmt::Debug for SileroCuda {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SileroCuda").finish_non_exhaustive()
    }
}

impl SileroCuda {
    /// Loads the pinned model file (as [`super::SileroV6::load`]) onto visible card `ordinal`.
    ///
    /// # Errors
    ///
    /// [`VadError::ModelFile`] as [`super::SileroV6::load`]; [`VadError::Device`] when the
    /// card, the `nlstm` kernels (not compiled in, or not built for the card) or cuBLASLt cannot
    /// be loaded, or the weights cannot be uploaded.
    pub fn open(model: &Path, ordinal: usize) -> Result<Arc<Self>, VadError> {
        let weights = super::read_pinned(model)?;
        Self::from_weights(weights, ordinal)
    }

    fn from_weights(weights: Weights, ordinal: usize) -> Result<Arc<Self>, VadError> {
        let dense = weights.dense();
        let runtime = NnRuntime::open(ordinal, Options::default()).map_err(device_err("card"))?;
        let device = SileroDevice::open(runtime, &dense)?;
        Ok(Arc::new(Self {
            stft: weights.stft,
            device: Mutex::new(device),
        }))
    }

    /// Device memory the model allocates: weights, one chunk's activations, the probabilities,
    /// the states, the exchange words and cuBLASLt's workspace.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn device_bytes() -> u64 {
        let floats = |n: usize| (n * size_of::<f32>()) as u64;
        let widths = [STFT_WIDTH, 512, 128, 64, 128, GATES];
        let weights: usize =
            widths.windows(2).map(|w| w[0] * w[1] + w[1]).sum::<usize>() + GATES * HIDDEN + HIDDEN;
        let acts: usize = widths.iter().map(|w| CHUNK_ROWS * w).sum();
        floats(weights + acts + CHUNK_ROWS + 4 * HIDDEN)
            + (2 * HIDDEN * size_of::<u64>()) as u64
            + MATMUL_WORKSPACE_BYTES as u64
    }

    /// A model for one scan: its own state and context over this device copy.
    #[must_use]
    pub fn model(self: &Arc<Self>) -> SileroGpu {
        SileroGpu {
            shared: Arc::clone(self),
            state: vec![0.0; 2 * HIDDEN],
            context: [0.0; CONTEXT],
            windows: Vec::new(),
            probs: Vec::new(),
            cpu: Duration::ZERO,
        }
    }
}

/// One scan's view of [`SileroCuda`]: its LSTM state and 64-sample context.
#[derive(Debug)]
pub struct SileroGpu {
    shared: Arc<SileroCuda>,
    /// `h` then `c`.
    state: Vec<f32>,
    context: [f32; CONTEXT],
    windows: Vec<f32>,
    probs: Vec<f32>,
    /// CPU time of the pushes since the last [`VadModel::take_cpu_time`].
    cpu: Duration,
}

impl VadModel for SileroGpu {
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
        if !pcm.len().is_multiple_of(FRAME) {
            return Err(VadError::PartialFrame(pcm.len()));
        }
        let started = ot_cpu::thread_cpu_time();
        self.probs.clear();
        fill_windows(&mut self.context, pcm, &mut self.windows);
        let stft = self.shared.stft.magnitude(&self.windows)?;
        debug_assert_eq!(stft.len(), self.windows.len() / INPUT * STFT_WIDTH);
        let outcome = self
            .shared
            .device
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .run(&stft, &mut self.state, &mut self.probs);
        self.cpu += ot_cpu::thread_cpu_time().saturating_sub(started);
        outcome?;
        if self.probs.iter().any(|p| !p.is_finite()) {
            return Err(VadError::Runtime(
                "the model produced a non-finite probability".to_owned(),
            ));
        }
        Ok(&self.probs)
    }

    fn reset(&mut self) {
        self.state.fill(0.0);
        self.context = [0.0; CONTEXT];
    }

    fn take_cpu_time(&mut self) -> Duration {
        std::mem::take(&mut self.cpu)
    }
}

#[cfg(test)]
mod tests {
    use super::{DEVICE_LEASE_BYTES, SileroCuda};

    #[test]
    fn the_device_model_fits_its_lease() {
        let bytes = SileroCuda::device_bytes();
        assert!(bytes > 32 << 20, "{bytes} leaves out cuBLASLt's workspace");
        assert!(bytes < DEVICE_LEASE_BYTES, "{bytes} > {DEVICE_LEASE_BYTES}");
    }
}
