//! Silero VAD v6 (16 kHz branch) in plain Rust on the CPU: no ONNX Runtime, no unsafe code.
//!
//! **Origin.** A port of `src/native/silero.rs` of scriptrs 0.5.1 (Apache-2.0, Praveen Perera,
//! <https://github.com/avencera/scriptrs>; `NOTICE` names it). scriptrs keeps that module
//! `pub(crate)`, behind its `cuda` feature (which would pull `cudakit` into a CPU-only VAD crate),
//! with a weight loader of its own and an AVX build selected through `unsafe`; carrying a patch
//! that exposes it would extend the patch list under `engine/upstream/` for a 700-line module, so
//! the arithmetic is ported and the rest is replaced: the weights are read from the model's own ONNX
//! protobuf with `prost`, which the workspace already pins, the matrix products go through `ndarray`, the encoder runs on
//! the engine's CPU pool when it is given one ([`SileroV6::on_pool`], else on the calling thread),
//! and the recurrence is the plain loop the compiler vectorises for the target.
//!
//! **Threads.** Everything before the LSTM sees one window, so a push's passes of
//! `WINDOWS_PER_PASS` (128) windows are encoded in parallel on the pool, and the calling thread runs
//! the recurrence over each pass as soon as it and every earlier pass are ready
//! (`ot_cpu::Compute::produce_in_order`): the sequential recurrence overlaps the encoding of the
//! passes after it. With a driver pool ([`SileroV6::driven_by`]) that sequential part runs on one
//! of the driver's threads instead of the calling thread, so the whole scan takes the priority of
//! the threads it was given, not of whichever thread asked for it (the engine gives the VAD its
//! own small pools, created before the `[cpu]` budget lowers the process's priority). Each push
//! counts the CPU time of every thread that worked on it ([`VadModel::take_cpu_time`]), so a
//! scan that waited for a CPU shows as wall time far above CPU time. A window's encoder output does not depend on
//! which windows share its products (`matrixmultiply`'s sgemm sums each element over the depth in
//! blocks fixed by the depth alone, `ot_cpu::gemm`), so the probabilities are the same bits on
//! any pool as on the calling thread.
//!
//! **Architecture.** Silero v6 is one STFT, four stride-1/2 convolutions with ReLU, one LSTM cell
//! (128 units) and a one-channel head with a sigmoid. A window is the 64 samples of the previous
//! frame's tail followed by 512 new samples; the recurrent state is the LSTM's `h` and `c`.
//! Everything before the LSTM sees one window and no state, so a block of windows goes through the
//! STFT, the convolutions and the LSTM input gates as matrix products, and only the recurrence
//! runs window by window.
//!
//! **STFT.** The model's STFT is a convolution with a 258 x 256 basis that is exactly a
//! periodic-Hann-windowed DFT (checked at load to within the basis's own FP32 rounding), so it runs
//! as a Hann-windowed 256-point real FFT (`realfft`) instead of a product with the basis: about
//! 4 % of the multiply-adds of that product, which was 39 % of a window's arithmetic. The
//! magnitudes differ from the product's by rounding only (a test bounds them against an f64 DFT);
//! the probabilities still meet faster-whisper's within 1e-4 with the same regions
//! (`tests/silero.rs`).
//!
//! **Weights.** The model file faster-whisper 1.2.1 ships and v0.7.0 runs
//! (`faster_whisper/assets/silero_vad_v6.onnx`, Silero v6.0 weights, MIT), pinned by
//! [`SILERO_V6_SHA256`] and checked at load, so a different file fails closed. Its initializers are
//! read straight from the ONNX protobuf: no ONNX Runtime, no conversion step and no second copy of
//! the weights. The other published v6 exports (`silero-vad` 6.2.x, which scriptrs' and the
//! `avencera/silero-vad-v6-safetensors` weights are, and which differ in every layer) would change
//! the probabilities, and with them the speech regions, against v0.7.0.
//!
//! **On a card.** [`SileroCuda`] (`[vad] device = "cuda"`) keeps the windowing and this STFT on
//! the CPU and runs the convolutions as dense per-window cuBLASLt products, the input gates and
//! the recurrence with its speech head (`nlstm_recurrence_head`) on the device, all in FP32 (the
//! `device` module). The CPU port here stays the reference and the path for every host without
//! a card.

use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use ndarray::linalg::general_mat_mul;
use ndarray::{ArrayView2, ArrayViewMut2};
use ot_cpu::Compute;
use sha2::{Digest, Sha256};

use self::recurrence::Recurrence;
use self::stft::Stft;
use crate::error::VadError;
use crate::frames::FRAME_SAMPLES;
use crate::model::VadModel;

mod dense;
mod device;
#[cfg(test)]
mod host_parity;
#[cfg(test)]
#[cfg(feature = "kernels")]
mod probe;
mod recurrence;
mod stft;
#[cfg(test)]
mod synthetic;
mod weights;

pub use device::{CHUNK_ROWS, DEVICE_LEASE_BYTES, SileroCuda, SileroGpu};

/// sha256 of `faster_whisper/assets/silero_vad_v6.onnx` in faster-whisper 1.2.1
/// (<https://github.com/SYSTRAN/faster-whisper/tree/v1.2.1/faster_whisper/assets>).
pub const SILERO_V6_SHA256: &str =
    "4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2";

/// The file name faster-whisper gives the model.
pub const SILERO_V6_FILE: &str = "silero_vad_v6.onnx";

const FRAME: usize = FRAME_SAMPLES as usize;
const CONTEXT: usize = 64;
const INPUT: usize = CONTEXT + FRAME;

/// The STFT as Silero runs it: a conv1d over a right-reflect-padded window with a DFT basis.
const FILTER: usize = 256;
const HOP: usize = 128;
const BINS: usize = FILTER / 2 + 1;
const REFLECT_PAD: usize = 64;
const STFT_FRAMES: usize = (INPUT + REFLECT_PAD - FILTER) / HOP + 1;

const HIDDEN: usize = 128;
const GATES: usize = 4 * HIDDEN;
const KERNEL: usize = 3;

/// The encoder convolutions as `(in channels, out channels, stride)`; all have kernel 3 and
/// padding 1 and are followed by ReLU.
const CONVS: [(usize, usize, usize); 4] =
    [(BINS, 128, 1), (128, 64, 2), (64, 64, 2), (64, HIDDEN, 1)];

/// Windows per pass through the encoder: enough rows for efficient matrix products, few enough
/// that the intermediate buffers stay in cache.
const WINDOWS_PER_PASS: usize = 128;

/// Gates per register tile of the recurrent product.
const TILE: usize = 64;

/// Silero v6 with its recurrent state and 64-sample context carried across calls.
pub struct SileroV6 {
    weights: Weights,
    h: Vec<f32>,
    c: Vec<f32>,
    context: [f32; CONTEXT],
    windows: Vec<f32>,
    probs: Vec<f32>,
    /// The pool the passes are encoded on; `None` encodes on the calling thread.
    compute: Option<Arc<Compute>>,
    /// The pool whose thread runs each push's recurrence; `None` runs it on the calling thread.
    driver: Option<Arc<Compute>>,
    /// CPU time the pushes used since the last [`VadModel::take_cpu_time`], nanoseconds: the
    /// recurrence's thread and every encoder pass.
    cpu_ns: Arc<AtomicU64>,
}

impl std::fmt::Debug for SileroV6 {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SileroV6")
            .field("compute", &self.compute.is_some())
            .finish_non_exhaustive()
    }
}

struct Weights {
    /// The STFT, a Hann-windowed real FFT ([`stft`]).
    stft: Stft,
    convs: [Conv; 4],
    /// `weight_ih` as PyTorch stores it, `[GATES, HIDDEN]`.
    input_gates: Vec<f32>,
    /// `bias_ih + bias_hh`.
    gate_bias: Vec<f32>,
    /// `weight_hh` in tiles of [`TILE`] gates, `[GATES / TILE, HIDDEN, TILE]`.
    recurrent_tiles: Vec<f32>,
    head: Vec<f32>,
    head_bias: f32,
}

struct Conv {
    inputs: usize,
    outputs: usize,
    stride: usize,
    /// `[outputs, KERNEL * inputs]`, tap-major to match the unfolded input rows.
    weight: Vec<f32>,
    bias: Vec<f32>,
}

impl SileroV6 {
    /// Loads the weights from `model`, checked against [`SILERO_V6_SHA256`].
    ///
    /// # Errors
    ///
    /// [`VadError::ModelFile`] when the file cannot be read, its hash differs or an initializer is
    /// missing or shaped differently.
    pub fn load(model: &Path) -> Result<Self, VadError> {
        Ok(Self::with_weights(read_pinned(model)?))
    }

    /// Builds the model from ONNX bytes, without the pin check.
    #[cfg(test)]
    fn from_onnx(bytes: &[u8]) -> Result<Self, String> {
        Ok(Self::with_weights(Weights::read(&weights::initializers(
            bytes,
        )?)?))
    }

    fn with_weights(weights: Weights) -> Self {
        Self {
            weights,
            h: vec![0.0; HIDDEN],
            c: vec![0.0; HIDDEN],
            context: [0.0; CONTEXT],
            windows: Vec::new(),
            probs: Vec::new(),
            compute: None,
            driver: None,
            cpu_ns: Arc::new(AtomicU64::new(0)),
        }
    }

    /// Encodes each push's passes on `compute`'s pool (the engine's one CPU pool) while the
    /// calling thread runs the recurrence; the probabilities are unchanged (module docs).
    #[must_use]
    pub fn on_pool(mut self, compute: Arc<Compute>) -> Self {
        self.compute = Some(compute);
        self
    }

    /// Runs each push's recurrence on a thread of `driver` (`Compute::run`) instead of the calling
    /// thread, so the scan takes the driver threads' priority whatever thread asks for it; the
    /// probabilities are unchanged. `driver` must not be the pool the passes are encoded on.
    #[must_use]
    pub fn driven_by(mut self, driver: Arc<Compute>) -> Self {
        self.driver = Some(driver);
        self
    }
}

/// The weights of the model file at `model`, checked against [`SILERO_V6_SHA256`].
fn read_pinned(model: &Path) -> Result<Weights, VadError> {
    let file_err = |reason: String| VadError::ModelFile {
        path: model.to_owned(),
        reason,
    };
    let bytes = std::fs::read(model).map_err(|e| file_err(e.to_string()))?;
    let hex: String = Sha256::digest(&bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    if hex != SILERO_V6_SHA256 {
        return Err(file_err(format!(
            "sha256 {hex} is not the pinned faster-whisper 1.2.1 file {SILERO_V6_SHA256}"
        )));
    }
    weights::initializers(&bytes)
        .and_then(|init| Weights::read(&init))
        .map_err(file_err)
}

/// Replaces `windows` with one window per frame of `pcm` (the 64 samples before it, then its 512),
/// carrying the last 64 samples in `context` to the next push.
fn fill_windows(context: &mut [f32; CONTEXT], pcm: &[f32], windows: &mut Vec<f32>) {
    windows.clear();
    windows.reserve(pcm.len() / FRAME * INPUT);
    for frame in pcm.chunks_exact(FRAME) {
        windows.extend_from_slice(context);
        windows.extend_from_slice(frame);
        context.copy_from_slice(&frame[FRAME - CONTEXT..]);
    }
}

impl Weights {
    /// The LSTM input gates (`x·W_ihᵀ + b_ih + b_hh`) of each window, `[windows, GATES]`.
    fn input_gates(&self, windows: &[f32], gates: &mut [f32]) -> Result<(), VadError> {
        let count = windows.len() / INPUT;
        let features = self.encode(windows)?;
        matmul_t(&features, &self.input_gates, gates, (count, HIDDEN, GATES))?;
        for row in gates.as_chunks_mut::<GATES>().0 {
            for (gate, bias) in row.iter_mut().zip(&self.gate_bias) {
                *gate += bias;
            }
        }
        Ok(())
    }

    /// The encoder output of each window, `[windows, HIDDEN]`.
    fn encode(&self, windows: &[f32]) -> Result<Vec<f32>, VadError> {
        let count = windows.len() / INPUT;
        let mut features = self.stft.magnitude(windows)?;
        let mut steps = STFT_FRAMES;
        for conv in &self.convs {
            (features, steps) = conv.forward(&features, count, steps)?;
        }
        Ok(features)
    }
}

impl Conv {
    /// Conv1d (kernel 3, padding 1) and ReLU over `[count, steps, inputs]`.
    fn forward(
        &self,
        x: &[f32],
        count: usize,
        steps: usize,
    ) -> Result<(Vec<f32>, usize), VadError> {
        let out_steps = (steps + 2 - KERNEL) / self.stride + 1;
        let row = KERNEL * self.inputs;
        // Unfold each output step's three taps into one row, zero where the padding falls
        // outside the window.
        let mut unfolded = vec![0.0; count * out_steps * row];
        for (window, rows) in x
            .chunks_exact(steps * self.inputs)
            .zip(unfolded.chunks_exact_mut(out_steps * row))
        {
            for (out_step, taps) in rows.chunks_exact_mut(row).enumerate() {
                for (tap, slot) in taps.chunks_exact_mut(self.inputs).enumerate() {
                    let Some(step) = (out_step * self.stride + tap).checked_sub(1) else {
                        continue;
                    };
                    if step < steps {
                        slot.copy_from_slice(&window[step * self.inputs..][..self.inputs]);
                    }
                }
            }
        }
        let mut out = vec![0.0; count * out_steps * self.outputs];
        matmul_t(
            &unfolded,
            &self.weight,
            &mut out,
            (count * out_steps, row, self.outputs),
        )?;
        for values in out.chunks_exact_mut(self.outputs) {
            for (value, bias) in values.iter_mut().zip(&self.bias) {
                *value = (*value + bias).max(0.0);
            }
        }
        Ok((out, out_steps))
    }
}

/// `c = a · bᵀ` for row-major `a [m, k]` and `b [n, k]`, with `(m, k, n)` given, through `ndarray`'s `matrixmultiply`.
fn matmul_t(
    a: &[f32],
    b: &[f32],
    c: &mut [f32],
    (m, k, n): (usize, usize, usize),
) -> Result<(), VadError> {
    let shape = |e: ndarray::ShapeError| VadError::Runtime(format!("matrix shape: {e}"));
    let a = ArrayView2::from_shape((m, k), a).map_err(shape)?;
    let b = ArrayView2::from_shape((n, k), b).map_err(shape)?;
    let mut c = ArrayViewMut2::from_shape((m, n), c).map_err(shape)?;
    general_mat_mul(1.0, &a, &b.t(), 0.0, &mut c);
    Ok(())
}

impl VadModel for SileroV6 {
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
        if !pcm.len().is_multiple_of(FRAME) {
            return Err(VadError::PartialFrame(pcm.len()));
        }
        match self.driver.clone() {
            Some(driver) => driver.run(|| self.classify(pcm))?,
            None => self.classify(pcm)?,
        }
        Ok(&self.probs)
    }

    fn reset(&mut self) {
        self.h.fill(0.0);
        self.c.fill(0.0);
        self.context = [0.0; CONTEXT];
    }

    fn take_cpu_time(&mut self) -> Duration {
        Duration::from_nanos(self.cpu_ns.swap(0, Ordering::Relaxed))
    }
}

/// Adds the CPU time the calling thread used since `from` to `total`.
fn charge(total: &AtomicU64, from: Duration) {
    let used = ot_cpu::thread_cpu_time().saturating_sub(from);
    total.fetch_add(
        u64::try_from(used.as_nanos()).unwrap_or(u64::MAX),
        Ordering::Relaxed,
    );
}

impl SileroV6 {
    /// One push's windows, encoder passes and recurrence, into `self.probs`.
    fn classify(&mut self, pcm: &[f32]) -> Result<(), VadError> {
        let started = ot_cpu::thread_cpu_time();
        // A pass made on this thread (no pool, or a push of one pass) is in `started`'s count.
        let here = std::thread::current().id();
        self.probs.clear();
        self.probs.reserve(pcm.len() / FRAME);
        fill_windows(&mut self.context, pcm, &mut self.windows);
        let Self {
            weights,
            h,
            c,
            windows,
            probs,
            compute,
            cpu_ns,
            ..
        } = self;
        let passes: Vec<&[f32]> = windows.chunks(WINDOWS_PER_PASS * INPUT).collect();
        let weights = &*weights;
        let encode = |i: usize| -> Result<Vec<f32>, VadError> {
            let from = ot_cpu::thread_cpu_time();
            let pass = passes.get(i).copied().unwrap_or_default();
            let mut gates = vec![0.0; (pass.len() / INPUT) * GATES];
            let encoded = weights.input_gates(pass, &mut gates);
            if std::thread::current().id() != here {
                charge(cpu_ns, from);
            }
            encoded.map(|()| gates)
        };
        let mut recurrence = Recurrence {
            weights,
            h,
            c,
            probs,
        };
        let mut recur = |gates: Result<Vec<f32>, VadError>| {
            recurrence.run(&mut gates?);
            Ok::<_, VadError>(())
        };
        let outcome = match compute {
            Some(pool) => pool.produce_in_order(passes.len(), encode, recur),
            None => (0..passes.len()).try_for_each(|i| recur(encode(i))),
        };
        charge(&self.cpu_ns, started);
        outcome?;
        if self.probs.iter().any(|p| !p.is_finite()) {
            return Err(VadError::Runtime(
                "the model produced a non-finite probability".to_owned(),
            ));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::synthetic::{model, signal, synthetic_onnx};
    use super::*;

    #[test]
    fn the_synthetic_weights_load() {
        assert!(SileroV6::from_onnx(&synthetic_onnx(None)).is_ok());
    }

    #[test]
    fn probabilities_do_not_depend_on_how_the_scan_is_split_into_blocks() {
        let pcm = signal(300);
        let mut whole = model();
        let all = whole.push(&pcm).unwrap().to_vec();
        assert_eq!(all.len(), 300);

        let mut split = model();
        let mut got = Vec::new();
        // 300 frames in blocks of 1, 130 (more than one encoder pass) and the rest.
        for part in [&pcm[..FRAME], &pcm[FRAME..131 * FRAME], &pcm[131 * FRAME..]] {
            got.extend_from_slice(split.push(part).unwrap());
        }
        assert_eq!(got.len(), all.len());
        let worst = got
            .iter()
            .zip(&all)
            .map(|(a, b)| (a - b).abs())
            .fold(0.0f32, f32::max);
        assert!(
            worst <= 1e-6,
            "a block split changed a probability by {worst}"
        );
    }

    #[test]
    fn a_pool_gives_the_calling_threads_probabilities_bit_for_bit() {
        // 700 frames: six passes, the last partial; pushed as 1, 299 and 400 frames, so the
        // state and the context carry across pushes and passes, on the calling thread and on
        // pools of 1, 2 and 5 threads.
        let pcm = signal(700);
        let parts = [&pcm[..FRAME], &pcm[FRAME..300 * FRAME], &pcm[300 * FRAME..]];
        let scan = |mut m: SileroV6| -> Vec<u32> {
            parts
                .iter()
                .flat_map(|part| m.push(part).unwrap().to_vec())
                .map(f32::to_bits)
                .collect()
        };
        let alone = scan(model());
        assert_eq!(alone.len(), 700);
        for threads in [1, 2, 5] {
            let pooled = scan(model().on_pool(Arc::new(Compute::new(threads).unwrap())));
            let differing = pooled.iter().zip(&alone).filter(|(a, b)| a != b).count();
            assert_eq!(pooled.len(), alone.len());
            assert_eq!(
                differing, 0,
                "{threads} threads change {differing} probabilities"
            );
        }
    }

    #[test]
    fn a_driver_pool_gives_the_calling_threads_probabilities_bit_for_bit() {
        // The recurrence on a driver thread, the passes on another pool: same bits, and the CPU
        // time of both is counted, then taken.
        let pcm = signal(700);
        let alone: Vec<u32> = model()
            .push(&pcm)
            .unwrap()
            .iter()
            .map(|p| p.to_bits())
            .collect();
        let mut driven = model()
            .on_pool(Arc::new(Compute::new(2).unwrap()))
            .driven_by(Arc::new(Compute::new(1).unwrap()));
        let mut got = Vec::new();
        for part in [&pcm[..FRAME], &pcm[FRAME..300 * FRAME], &pcm[300 * FRAME..]] {
            got.extend(driven.push(part).unwrap().iter().map(|p| p.to_bits()));
        }
        assert_eq!(got, alone);
        let cpu = driven.take_cpu_time();
        assert!(cpu > Duration::ZERO, "no CPU time counted");
        assert_eq!(
            driven.take_cpu_time(),
            Duration::ZERO,
            "the count was not taken"
        );
    }

    #[test]
    fn the_cpu_time_counts_a_scan_on_the_calling_thread() {
        let mut m = model();
        m.push(&signal(300)).unwrap();
        assert!(m.take_cpu_time() > Duration::ZERO);
    }

    #[test]
    fn the_context_and_state_carry_changes_what_the_next_frame_scores() {
        // Two different histories before the same frame must give different probabilities,
        // otherwise nothing is carried.
        let tail = signal(1);
        let mut a = model();
        let mut b = model();
        a.push(&signal(40)).unwrap();
        let other: Vec<f32> = signal(40).iter().map(|x| -x * 0.3).collect();
        b.push(&other).unwrap();
        let pa = a.push(&tail).unwrap().to_vec();
        let pb = b.push(&tail).unwrap().to_vec();
        assert_ne!(pa, pb);
    }

    #[test]
    fn reset_forgets_the_previous_recording() {
        let pcm = signal(60);
        let mut m = model();
        let first = m.push(&pcm).unwrap().to_vec();
        m.reset();
        let second = m.push(&pcm).unwrap().to_vec();
        assert_eq!(first, second);
    }

    #[test]
    fn a_partial_frame_is_refused() {
        let mut m = model();
        assert!(matches!(
            m.push(&[0.0; 511]),
            Err(VadError::PartialFrame(511))
        ));
    }

    #[test]
    fn an_empty_push_returns_no_probabilities() {
        let mut m = model();
        assert!(m.push(&[]).unwrap().is_empty());
    }

    #[test]
    fn a_file_that_is_not_the_pinned_model_is_refused() {
        let dir = tempfile::tempdir().unwrap();
        let fake = dir.path().join(SILERO_V6_FILE);
        std::fs::write(&fake, synthetic_onnx(None)).unwrap();
        let err = SileroV6::load(&fake).err();
        assert!(
            matches!(&err, Some(VadError::ModelFile { reason, .. }) if reason.contains("sha256")),
            "{err:?}"
        );
    }
}
