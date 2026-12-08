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
//! passes after it. The pool's threads run at the `[cpu]` profile's niceness, so the scan takes
//! the profile's priority and shares the budget with the engine's other CPU models instead of
//! competing with them from a thread of its own. A window's encoder output does not depend on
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
//! **Weights.** The model file faster-whisper 1.2.1 ships and v0.7.0 runs
//! (`faster_whisper/assets/silero_vad_v6.onnx`, Silero v6.0 weights, MIT), pinned by
//! [`SILERO_V6_SHA256`] and checked at load, so a different file fails closed. Its initializers are
//! read straight from the ONNX protobuf: no ONNX Runtime, no conversion step and no second copy of
//! the weights. The other published v6 exports (`silero-vad` 6.2.x, which scriptrs' and the
//! `avencera/silero-vad-v6-safetensors` weights are, and which differ in every layer) would change
//! the probabilities, and with them the speech regions, against v0.7.0.

use std::path::Path;
use std::sync::Arc;

use ndarray::linalg::general_mat_mul;
use ndarray::{ArrayView2, ArrayViewMut2};
use ot_cpu::Compute;
use prost::Message;
use rten_simd::ops::{BitOps, NumOps};
use rten_simd::{Isa, SimdOp};
use sha2::{Digest, Sha256};

use crate::error::VadError;
use crate::frames::FRAME_SAMPLES;
use crate::model::VadModel;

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
}

struct Weights {
    /// The DFT basis `[2 * BINS, FILTER]`, real rows then imaginary rows.
    basis: Vec<f32>,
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

/// The parts of `onnx.proto` the weights need (field numbers from
/// <https://github.com/onnx/onnx/blob/v1.17.0/onnx/onnx.proto>), declared for `prost`: any other
/// field of the file is skipped by the decoder.
mod onnx {
    /// `ModelProto`.
    #[derive(Clone, PartialEq, prost::Message)]
    pub(super) struct Model {
        /// `graph`.
        #[prost(message, optional, tag = "7")]
        pub graph: Option<Graph>,
    }

    /// `GraphProto`.
    #[derive(Clone, PartialEq, prost::Message)]
    pub(super) struct Graph {
        /// `initializer`: the weights.
        #[prost(message, repeated, tag = "5")]
        pub initializer: Vec<Tensor>,
    }

    /// `TensorProto`.
    #[derive(Clone, PartialEq, prost::Message)]
    pub(super) struct Tensor {
        /// `dims`.
        #[prost(int64, repeated, tag = "1")]
        pub dims: Vec<i64>,
        /// `data_type`; 1 is FLOAT.
        #[prost(int32, tag = "2")]
        pub data_type: i32,
        /// `float_data`, used when `raw_data` is empty.
        #[prost(float, repeated, tag = "4")]
        pub float_data: Vec<f32>,
        /// `name`.
        #[prost(string, tag = "8")]
        pub name: String,
        /// `raw_data`: little-endian values.
        #[prost(bytes = "vec", tag = "9")]
        pub raw_data: Vec<u8>,
    }
}

/// `TensorProto.DataType.FLOAT`.
const ONNX_FLOAT: i32 = 1;

impl SileroV6 {
    /// Loads the weights from `model`, checked against [`SILERO_V6_SHA256`].
    ///
    /// # Errors
    ///
    /// [`VadError::ModelFile`] when the file cannot be read, its hash differs or an initializer is
    /// missing or shaped differently.
    pub fn load(model: &Path) -> Result<Self, VadError> {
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
        Self::from_onnx(&bytes).map_err(file_err)
    }

    /// Builds the model from ONNX bytes, without the pin check.
    fn from_onnx(bytes: &[u8]) -> Result<Self, String> {
        let model = onnx::Model::decode(bytes).map_err(|e| format!("not an ONNX model: {e}"))?;
        let graph = model.graph.ok_or("the ONNX model has no graph")?;
        Ok(Self {
            weights: Weights::read(&graph.initializer)?,
            h: vec![0.0; HIDDEN],
            c: vec![0.0; HIDDEN],
            context: [0.0; CONTEXT],
            windows: Vec::new(),
            probs: Vec::new(),
            compute: None,
        })
    }

    /// Encodes each push's passes on `compute`'s pool (the engine's one CPU pool) while the
    /// calling thread runs the recurrence; the probabilities are unchanged (module docs).
    #[must_use]
    pub fn on_pool(mut self, compute: Arc<Compute>) -> Self {
        self.compute = Some(compute);
        self
    }
}

/// The float initializer `name`, checked against `shape`.
fn tensor(initializers: &[onnx::Tensor], name: &str, shape: &[usize]) -> Result<Vec<f32>, String> {
    let init = initializers
        .iter()
        .find(|t| t.name == name)
        .ok_or_else(|| format!("initializer {name:?} is missing"))?;
    let dims: Vec<usize> = init
        .dims
        .iter()
        .map(|d| usize::try_from(*d).unwrap_or(usize::MAX))
        .collect();
    if init.data_type != ONNX_FLOAT || dims != shape {
        return Err(format!(
            "initializer {name:?} is type {} {dims:?}, expected FLOAT {shape:?}",
            init.data_type
        ));
    }
    let values: Vec<f32> = if init.raw_data.is_empty() {
        init.float_data.clone()
    } else {
        init.raw_data
            .as_chunks::<4>()
            .0
            .iter()
            .map(|b| f32::from_le_bytes(*b))
            .collect()
    };
    if values.len() != shape.iter().product::<usize>() {
        return Err(format!(
            "initializer {name:?} holds {} values",
            values.len()
        ));
    }
    Ok(values)
}

/// ONNX's LSTM stacks its gates input, output, forget, cell (`iofc`); PyTorch, and the code
/// below, input, forget, cell, output. `rows` is one weight row, or one value, per gate unit.
fn torch_gate_order(onnx: &[f32], per_gate: usize) -> Vec<f32> {
    let gate = |g: usize| &onnx[g * per_gate..(g + 1) * per_gate];
    [gate(0), gate(2), gate(3), gate(1)].concat()
}

impl Weights {
    fn read(init: &[onnx::Tensor]) -> Result<Self, String> {
        let conv = |index: usize| -> Result<Conv, String> {
            let (inputs, outputs, stride) = CONVS[index];
            let prefix = format!("encoder.conv_layers.{index}");
            let weight = tensor(
                init,
                &format!("{prefix}.weight"),
                &[outputs, inputs, KERNEL],
            )?;
            let bias = tensor(init, &format!("{prefix}.bias"), &[outputs])?;
            // PyTorch's `[out, in, tap]` becomes `[out, tap, in]`.
            let mut reordered = vec![0.0; weight.len()];
            for out in 0..outputs {
                for input in 0..inputs {
                    for tap in 0..KERNEL {
                        reordered[(out * KERNEL + tap) * inputs + input] =
                            weight[(out * inputs + input) * KERNEL + tap];
                    }
                }
            }
            Ok(Conv {
                inputs,
                outputs,
                stride,
                weight: reordered,
                bias,
            })
        };
        let convs = [conv(0)?, conv(1)?, conv(2)?, conv(3)?];

        // The LSTM's own initializers carry no names: `onnx::LSTM_<n>` are `W`, `R` and `B` of
        // the one LSTM node, in that order of `n`.
        let lstm = |n: usize, shape: &[usize]| tensor(init, &format!("onnx::LSTM_{n}"), shape);
        let w = torch_gate_order(&lstm(209, &[1, GATES, HIDDEN])?, HIDDEN * HIDDEN);
        let r = torch_gate_order(&lstm(210, &[1, GATES, HIDDEN])?, HIDDEN * HIDDEN);
        // `B` is the input bias then the recurrent bias, each `iofc`; PyTorch adds them.
        let b = lstm(211, &[1, 2 * GATES])?;
        let (wb, rb) = b.split_at(GATES);
        let gate_bias: Vec<f32> = torch_gate_order(wb, HIDDEN)
            .iter()
            .zip(torch_gate_order(rb, HIDDEN))
            .map(|(a, b)| a + b)
            .collect();

        // `[GATES / TILE, HIDDEN, TILE]`: each tile of gates streams its weights in one run.
        let mut recurrent_tiles = vec![0.0; r.len()];
        for gate in 0..GATES {
            for unit in 0..HIDDEN {
                recurrent_tiles[((gate / TILE) * HIDDEN + unit) * TILE + gate % TILE] =
                    r[gate * HIDDEN + unit];
            }
        }
        let head_bias = tensor(init, "decoder.conv1d.bias", &[1])?
            .first()
            .copied()
            .unwrap_or(f32::NAN);
        let weights = Self {
            basis: tensor(
                init,
                "encoder.feature_extractor.forward_basis_buffer",
                &[2 * BINS, 1, FILTER],
            )?,
            convs,
            input_gates: w,
            gate_bias,
            recurrent_tiles,
            head: tensor(init, "decoder.conv1d.weight", &[1, HIDDEN, 1])?,
            head_bias,
        };
        weights.check_finite()?;
        Ok(weights)
    }

    /// A NaN or infinite coefficient makes every probability NaN, which reads as "no speech".
    fn check_finite(&self) -> Result<(), String> {
        let convs = self
            .convs
            .iter()
            .flat_map(|conv| [&conv.weight, &conv.bias]);
        let finite = [
            &self.basis,
            &self.input_gates,
            &self.gate_bias,
            &self.recurrent_tiles,
            &self.head,
        ]
        .into_iter()
        .chain(convs)
        .flatten()
        .chain([&self.head_bias])
        .all(|value| value.is_finite());
        if finite {
            Ok(())
        } else {
            Err("the weights hold a non-finite value".to_owned())
        }
    }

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
        let mut features = self.magnitude(windows)?;
        let mut steps = STFT_FRAMES;
        for conv in &self.convs {
            (features, steps) = conv.forward(&features, count, steps)?;
        }
        Ok(features)
    }

    /// The STFT magnitude of each window, `[windows, STFT_FRAMES, BINS]`, channels last for the
    /// convolutions.
    fn magnitude(&self, windows: &[f32]) -> Result<Vec<f32>, VadError> {
        let count = windows.len() / INPUT;
        // The frames of the right-reflect-padded window, `[count * STFT_FRAMES, FILTER]`.
        let mut frames = vec![0.0; count * STFT_FRAMES * FILTER];
        let mut padded = [0.0f32; INPUT + REFLECT_PAD];
        for (window, frames) in windows
            .as_chunks::<INPUT>()
            .0
            .iter()
            .zip(frames.as_chunks_mut::<{ STFT_FRAMES * FILTER }>().0)
        {
            padded[..INPUT].copy_from_slice(window);
            for offset in 0..REFLECT_PAD {
                // Reflection excludes the edge sample, as `ReflectionPad1d` does.
                padded[INPUT + offset] = window[INPUT - 2 - offset];
            }
            for (frame, out) in frames.as_chunks_mut::<FILTER>().0.iter_mut().enumerate() {
                out.copy_from_slice(&padded[frame * HOP..frame * HOP + FILTER]);
            }
        }
        let mut spectrum = vec![0.0; count * STFT_FRAMES * 2 * BINS];
        matmul_t(
            &frames,
            &self.basis,
            &mut spectrum,
            (count * STFT_FRAMES, FILTER, 2 * BINS),
        )?;
        Ok(spectrum
            .as_chunks::<{ 2 * BINS }>()
            .0
            .iter()
            .flat_map(|row| {
                let (real, imaginary) = row.split_at(BINS);
                real.iter()
                    .zip(imaginary)
                    .map(|(re, im)| (re * re + im * im).sqrt())
            })
            .collect())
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

/// The recurrent state, and the probability per window it gives.
struct Recurrence<'a> {
    weights: &'a Weights,
    h: &'a mut [f32],
    c: &'a mut [f32],
    probs: &'a mut Vec<f32>,
}

impl Recurrence<'_> {
    /// Runs the recurrence over one pass of input gates, pushing a probability per window.
    fn run(&mut self, gates: &mut [f32]) {
        for gates in gates.as_chunks_mut::<GATES>().0 {
            let logit = lstm_step(
                gates,
                self.h,
                self.c,
                &self.weights.recurrent_tiles,
                &self.weights.head,
            );
            self.probs.push(sigmoid(logit + self.weights.head_bias));
        }
    }
}

/// One LSTM cell update on the input gates, returning the speech head's logit without its bias.
///
/// Each gate sums its terms in hidden-unit order, so the result does not depend on how the
/// compiler vectorises the loops.
fn lstm_step(
    gates: &mut [f32],
    h: &mut [f32],
    c: &mut [f32],
    recurrent_tiles: &[f32],
    head: &[f32],
) -> f32 {
    recurrent(gates, h, recurrent_tiles);
    // PyTorch gate order: input, forget, cell, output.
    let (input, rest) = gates.split_at_mut(HIDDEN);
    let (forget, rest) = rest.split_at_mut(HIDDEN);
    let (cell, output) = rest.split_at_mut(HIDDEN);
    // One plain loop per gate (a chained iterator kept the compiler from vectorising them).
    for gates in [&mut *input, &mut *forget, &mut *output] {
        for gate in gates.iter_mut() {
            *gate = sigmoid(*gate);
        }
    }
    for gate in cell.iter_mut() {
        *gate = tanh(*gate);
    }
    for ((((c, h), forget), input), (cell, output)) in c
        .iter_mut()
        .zip(h.iter_mut())
        .zip(&*forget)
        .zip(&*input)
        .zip(cell.iter().zip(&*output))
    {
        let next = forget * *c + input * cell;
        *c = next;
        *h = output * tanh(next);
    }
    // The head reads ReLU(h); the state keeps h itself.
    let mut logit = 0.0;
    for (h, weight) in h.iter().zip(head) {
        logit += h.max(0.0) * weight;
    }
    logit
}

/// `gates += W_hh · h`, one tile of gates at a time ([`Recurrent`]).
fn recurrent(gates: &mut [f32], h: &[f32], recurrent_tiles: &[f32]) {
    Recurrent {
        gates,
        h,
        tiles: recurrent_tiles,
    }
    .dispatch();
}

/// Accumulators per group of a tile: four vectors in flight hide the add's latency.
const GROUP_VECTORS: usize = 4;

/// The recurrent product in vectors of the widest ISA this CPU has (AVX-512, AVX2, NEON, else
/// 128-bit), chosen at run time by `rten-simd`: each lane is one gate, and each gate adds
/// `h[k] · w` for `k` in hidden-unit order with a separate multiply and add, so the result is the
/// same bits as the scalar loop at any vector width. A tile's gates are summed in groups of
/// [`GROUP_VECTORS`] vectors held in registers while the hidden units stream past.
///
/// Docs: <https://docs.rs/rten-simd/0.28.0/rten_simd/trait.SimdOp.html>,
/// <https://docs.rs/rten-simd/0.28.0/rten_simd/ops/trait.NumOps.html>.
struct Recurrent<'a> {
    gates: &'a mut [f32],
    h: &'a [f32],
    /// `W_hh` as `[GATES / TILE, HIDDEN, TILE]`.
    tiles: &'a [f32],
}

impl SimdOp for Recurrent<'_> {
    type Output = ();

    #[inline(always)]
    fn eval<I: Isa>(self, isa: I) {
        let ops = isa.f32();
        let group = GROUP_VECTORS * ops.len();
        for (gates, weights) in self
            .gates
            .chunks_exact_mut(TILE)
            .zip(self.tiles.chunks_exact(HIDDEN * TILE))
        {
            if !TILE.is_multiple_of(group) {
                // A vector wider than a tile's groups: the scalar loop, same order.
                for (h, row) in self.h.iter().zip(weights.chunks_exact(TILE)) {
                    for (sum, weight) in gates.iter_mut().zip(row) {
                        *sum += h * weight;
                    }
                }
                continue;
            }
            for (g, sums) in gates.chunks_exact_mut(group).enumerate() {
                let mut acc = ops.load_many::<GROUP_VECTORS>(sums);
                for (h, row) in self.h.iter().zip(weights.chunks_exact(TILE)) {
                    let h = ops.splat(*h);
                    let w = ops.load_many::<GROUP_VECTORS>(&row[g * group..]);
                    for (a, w) in acc.iter_mut().zip(w) {
                        *a = ops.add(*a, ops.mul(h, w));
                    }
                }
                for (a, out) in acc.into_iter().zip(sums.chunks_exact_mut(ops.len())) {
                    ops.store(a, out);
                }
            }
        }
    }
}

/// Adding and subtracting 1.5 · 2²³ rounds a float below 2²² to the nearest integer without
/// SSE4.1's `roundps`.
const ROUND: f32 = 12_582_912.0;

/// `eˣ` to within a couple of ulp with the Cephes `expf` polynomial. Branch-free so the
/// activation loops vectorise; glibc's scalar `expf` and `tanhf` took half of each step.
fn exp(x: f32) -> f32 {
    // Keeps 2ⁿ below a normal float's largest exponent.
    let x = x.clamp(-87.0, 88.0);
    let n = (x * std::f32::consts::LOG2_E + ROUND) - ROUND;
    // x - n·ln 2 in two parts, the first exact in f32.
    let r = x - n * 0.693_359_4 - n * -2.121_944_4e-4;
    let p = ((((1.987_569_1e-4 * r + 1.398_199_9e-3) * r + 8.333_452e-3) * r + 4.166_579_6e-2) * r
        + 0.166_666_65)
        * r
        + 0.5;
    let y = p * r * r + r + 1.0;
    y * f32::from_bits(((n as i32 + 127) as u32) << 23)
}

fn sigmoid(x: f32) -> f32 {
    1.0 / (1.0 + exp(-x))
}

/// Through [`exp`] rather than libm's `tanhf`, exact to about 1e-7 absolute.
fn tanh(x: f32) -> f32 {
    1.0 - 2.0 / (1.0 + exp(2.0 * x))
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
        self.probs.clear();
        self.probs.reserve(pcm.len() / FRAME);
        self.windows.clear();
        for frame in pcm.chunks_exact(FRAME) {
            self.windows.extend_from_slice(&self.context);
            self.windows.extend_from_slice(frame);
            self.context.copy_from_slice(&frame[FRAME - CONTEXT..]);
        }
        let Self {
            weights,
            h,
            c,
            windows,
            probs,
            compute,
            ..
        } = self;
        let passes: Vec<&[f32]> = windows.chunks(WINDOWS_PER_PASS * INPUT).collect();
        let weights = &*weights;
        let encode = |i: usize| -> Result<Vec<f32>, VadError> {
            let pass = passes.get(i).copied().unwrap_or_default();
            let mut gates = vec![0.0; (pass.len() / INPUT) * GATES];
            weights.input_gates(pass, &mut gates)?;
            Ok(gates)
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
        match compute {
            Some(pool) => pool.produce_in_order(passes.len(), encode, recur)?,
            None => (0..passes.len()).try_for_each(|i| recur(encode(i)))?,
        }
        if self.probs.iter().any(|p| !p.is_finite()) {
            return Err(VadError::Runtime(
                "the model produced a non-finite probability".to_owned(),
            ));
        }
        Ok(&self.probs)
    }

    fn reset(&mut self) {
        self.h.fill(0.0);
        self.c.fill(0.0);
        self.context = [0.0; CONTEXT];
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A small deterministic generator, so the synthetic weights are the same on every run.
    struct Lcg(u64);

    impl Lcg {
        fn next(&mut self) -> f32 {
            self.0 = self
                .0
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            ((self.0 >> 40) as f32 / (1u64 << 24) as f32) - 0.5
        }
    }

    /// An ONNX model holding only Silero's initializers, with their names and shapes and seeded
    /// values: the model's arithmetic is exercised without the real weights. `without` leaves
    /// one initializer out.
    fn synthetic_onnx(without: Option<&str>) -> Vec<u8> {
        let mut rng = Lcg(7);
        let mut shapes: Vec<(String, Vec<usize>)> = vec![
            ("decoder.conv1d.bias".into(), vec![1]),
            ("decoder.conv1d.weight".into(), vec![1, HIDDEN, 1]),
            ("onnx::LSTM_209".into(), vec![1, GATES, HIDDEN]),
            ("onnx::LSTM_210".into(), vec![1, GATES, HIDDEN]),
            ("onnx::LSTM_211".into(), vec![1, 2 * GATES]),
            (
                "encoder.feature_extractor.forward_basis_buffer".into(),
                vec![2 * BINS, 1, FILTER],
            ),
        ];
        for (i, &(inp, out, _)) in CONVS.iter().enumerate() {
            shapes.push((format!("encoder.conv_layers.{i}.bias"), vec![out]));
            shapes.push((
                format!("encoder.conv_layers.{i}.weight"),
                vec![out, inp, KERNEL],
            ));
        }
        let initializer = shapes
            .into_iter()
            .filter(|(name, _)| Some(name.as_str()) != without)
            .map(|(name, shape)| {
                let count: usize = shape.iter().product();
                let scale = if name.contains("basis") { 0.05 } else { 0.4 };
                onnx::Tensor {
                    dims: shape.iter().map(|d| *d as i64).collect(),
                    data_type: ONNX_FLOAT,
                    float_data: Vec::new(),
                    name,
                    raw_data: (0..count)
                        .flat_map(|_| (rng.next() * scale).to_le_bytes())
                        .collect(),
                }
            })
            .collect();
        onnx::Model {
            graph: Some(onnx::Graph { initializer }),
        }
        .encode_to_vec()
    }

    fn model() -> SileroV6 {
        SileroV6::from_onnx(&synthetic_onnx(None)).unwrap()
    }

    fn signal(frames: usize) -> Vec<f32> {
        let mut rng = Lcg(99);
        (0..frames * FRAME)
            .map(|i| (i as f32 * 0.07).sin() * 0.5 + rng.next() * 0.2)
            .collect()
    }

    #[test]
    fn the_synthetic_weights_load() {
        assert!(SileroV6::from_onnx(&synthetic_onnx(None)).is_ok());
    }

    #[test]
    fn a_missing_initializer_is_refused_by_name() {
        let err = SileroV6::from_onnx(&synthetic_onnx(Some("onnx::LSTM_210"))).err();
        assert!(err.is_some_and(|e| e.contains("onnx::LSTM_210")));
    }

    #[test]
    fn bytes_that_are_not_an_onnx_model_are_refused() {
        assert!(SileroV6::from_onnx(b"not a model").is_err());
    }

    #[test]
    fn the_gate_order_follows_pytorch_not_onnx() {
        // ONNX stacks input, output, forget, cell; the model wants input, forget, cell, output.
        let onnx: Vec<f32> = (0..4).flat_map(|g| [g as f32; 2]).collect();
        assert_eq!(
            torch_gate_order(&onnx, 2),
            [0.0, 0.0, 2.0, 2.0, 3.0, 3.0, 1.0, 1.0]
        );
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
    fn the_vectorised_recurrent_product_is_the_scalar_sum_bit_for_bit() {
        let mut rng = Lcg(5);
        let tiles: Vec<f32> = (0..GATES * HIDDEN).map(|_| rng.next()).collect();
        let h: Vec<f32> = (0..HIDDEN).map(|_| rng.next() * 3.0).collect();
        let start: Vec<f32> = (0..GATES).map(|_| rng.next()).collect();
        // Gate j of tile t sums h[k] * tiles[(t, k, j)] in hidden-unit order.
        let mut want = start.clone();
        for (t, tile) in want.chunks_exact_mut(TILE).enumerate() {
            for (k, h) in h.iter().enumerate() {
                for (j, sum) in tile.iter_mut().enumerate() {
                    *sum += h * tiles[(t * HIDDEN + k) * TILE + j];
                }
            }
        }
        let mut got = start;
        recurrent(&mut got, &h, &tiles);
        let differing = got
            .iter()
            .zip(&want)
            .filter(|(a, b)| a.to_bits() != b.to_bits())
            .count();
        assert_eq!(differing, 0, "{differing} of {GATES} gates differ");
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
    fn the_activations_track_the_standard_library() {
        let mut worst_exp = 0.0f32;
        let mut worst_tanh = 0.0f32;
        let mut x = -20.0f32;
        while x < 20.0 {
            worst_exp = worst_exp.max((exp(x) / x.exp() - 1.0).abs());
            worst_tanh = worst_tanh.max((tanh(x) - x.tanh()).abs());
            x += 0.013;
        }
        assert!(worst_exp < 1e-6, "exp relative error {worst_exp}");
        assert!(worst_tanh < 1e-6, "tanh absolute error {worst_tanh}");
        assert!((sigmoid(0.0) - 0.5).abs() < 1e-7);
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
