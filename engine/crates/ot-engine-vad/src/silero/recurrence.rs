//! Silero's sequential part: the LSTM cell window by window over the encoder's input gates, its
//! recurrent product vectorised for the CPU's widest ISA, and the branch-free activations.

use rten_simd::ops::{BitOps, NumOps};
use rten_simd::{Isa, SimdOp};

use super::{GATES, HIDDEN, TILE, Weights};

/// The recurrent state, and the probability per window it gives.
pub(super) struct Recurrence<'a> {
    pub(super) weights: &'a Weights,
    pub(super) h: &'a mut [f32],
    pub(super) c: &'a mut [f32],
    pub(super) probs: &'a mut Vec<f32>,
}

impl Recurrence<'_> {
    /// Runs the recurrence over one pass of input gates, pushing a probability per window.
    pub(super) fn run(&mut self, gates: &mut [f32]) {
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
pub(super) fn lstm_step(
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
pub(super) fn recurrent(gates: &mut [f32], h: &[f32], recurrent_tiles: &[f32]) {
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
pub(super) fn exp(x: f32) -> f32 {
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

pub(super) fn sigmoid(x: f32) -> f32 {
    1.0 / (1.0 + exp(-x))
}

/// Through [`exp`] rather than libm's `tanhf`, exact to about 1e-7 absolute.
pub(super) fn tanh(x: f32) -> f32 {
    1.0 - 2.0 / (1.0 + exp(2.0 * x))
}

#[cfg(test)]
mod tests {
    use super::super::synthetic::Lcg;
    use super::super::{GATES, HIDDEN, TILE};
    use super::{exp, recurrent, sigmoid, tanh};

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
}
