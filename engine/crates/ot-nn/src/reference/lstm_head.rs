//! Host reference of `nlstm_recurrence_head`: one item's forward LSTM recurrence from a given
//! state with a speech head per step, `sigmoid(Σ_k relu(h_t[k]) · w[k] + b)`, as Silero VAD v6
//! runs its LSTM cell and decoder (faster-whisper 1.2.1's `silero_vad_v6.onnx`: an `LSTM` of
//! hidden width 128, then `ReLU`, a one-channel `Conv1d` with kernel 1 and `Sigmoid`).
//!
//! The kernel's boundary: the input gates arrive packed (row `t`, column `unit · 4 + gate`) with
//! `b_ih + b_hh` already added by the projection, `W_hh` in packed rows
//! ([`super::lstm::pack_rows`]); the state goes in and comes out as FP32 `h` and `c`.
//! Arithmetic is `f64` from the FP32 inputs and state; the probabilities, the hidden outputs and
//! the final state are rounded once to FP32.

use super::head::sigmoid_f64 as sigmoid;
use super::lstm::GATES;

/// The speech head: `[hidden]` weights and a bias.
#[derive(Debug, Clone, Copy)]
pub struct Head<'a> {
    /// The one-channel convolution's weights.
    pub weights: &'a [f32],
    /// Its bias.
    pub bias: f32,
}

/// An LSTM state in FP32: the hidden vector and the cell.
#[derive(Debug, Clone, PartialEq)]
pub struct State {
    /// `h`, `[hidden]`.
    pub h: Vec<f32>,
    /// `c`, `[hidden]`.
    pub c: Vec<f32>,
}

impl State {
    /// The zero state a recording starts from.
    #[must_use]
    pub fn zeros(hidden: usize) -> Self {
        Self {
            h: vec![0.0; hidden],
            c: vec![0.0; hidden],
        }
    }

    /// `h` then `c`: the kernel's `state_in` and `state_out` layout.
    #[must_use]
    pub(crate) fn to_words(&self) -> Vec<f32> {
        self.h.iter().chain(&self.c).copied().collect()
    }

    /// The state from the kernel's layout (`h` then `c`).
    #[cfg(test)]
    #[must_use]
    pub(crate) fn from_words(words: &[f32]) -> Self {
        let (h, c) = words.split_at(words.len() / 2);
        Self {
            h: h.to_vec(),
            c: c.to_vec(),
        }
    }
}

/// What one run of the recurrence gives.
#[derive(Debug, Clone, PartialEq)]
pub struct HeadRun {
    /// One probability per step.
    pub probs: Vec<f32>,
    /// `[steps][hidden]`: each step's `h` (not an output of the kernel; the tests read it to
    /// compare the head against the FP16 output `nlstm_recurrence` would have given).
    pub hidden: Vec<f32>,
    /// The state after the last step (the given state when there are no steps).
    pub state: State,
}

/// The head's probability for one hidden vector, in `f64` from FP32 `h`.
#[must_use]
pub fn head_probability(h: &[f32], head: Head<'_>) -> f32 {
    let logit: f64 = h
        .iter()
        .zip(head.weights)
        .map(|(h, w)| f64::from(h.max(0.0)) * f64::from(*w))
        .sum();
    sigmoid(logit + f64::from(head.bias)) as f32
}

/// `nlstm_recurrence_head` over `gates` `[steps][4 · hidden]` from `state`.
///
/// # Panics
///
/// When `gates` is not whole rows of `4 · hidden`, `w_hh` is not `[4 · hidden, hidden]`, or the
/// head or the state is not `hidden` wide.
#[must_use]
pub fn recurrence_head(gates: &[f32], w_hh: &[f32], head: Head<'_>, state: &State) -> HeadRun {
    let hidden = state.h.len();
    assert_eq!(state.c.len(), hidden, "state c width");
    assert_eq!(head.weights.len(), hidden, "head width");
    assert_eq!(w_hh.len(), GATES * hidden * hidden, "W_hh shape");
    assert!(
        gates.len().is_multiple_of(GATES * hidden),
        "gates are whole rows"
    );
    let mut h: Vec<f64> = state.h.iter().map(|v| f64::from(*v)).collect();
    let mut c: Vec<f64> = state.c.iter().map(|v| f64::from(*v)).collect();
    let steps = gates.len() / (GATES * hidden);
    let mut probs = Vec::with_capacity(steps);
    let mut outputs = Vec::with_capacity(steps * hidden);
    for gx in gates.chunks_exact(GATES * hidden) {
        let mut next = vec![0.0f64; hidden];
        for (u, value) in next.iter_mut().enumerate() {
            let mut pre = [0.0f64; GATES];
            for (g, p) in pre.iter_mut().enumerate() {
                let col = u * GATES + g;
                let wh: f64 = w_hh[col * hidden..][..hidden]
                    .iter()
                    .zip(&h)
                    .map(|(w, v)| f64::from(*w) * v)
                    .sum();
                *p = f64::from(gx[col]) + wh;
            }
            let (i, f, g, o) = (
                sigmoid(pre[0]),
                sigmoid(pre[1]),
                pre[2].tanh(),
                sigmoid(pre[3]),
            );
            c[u] = f * c[u] + i * g;
            *value = o * c[u].tanh();
        }
        h = next;
        let row: Vec<f32> = h.iter().map(|v| *v as f32).collect();
        let logit: f64 = h
            .iter()
            .zip(head.weights)
            .map(|(h, w)| h.max(0.0) * f64::from(*w))
            .sum();
        probs.push(sigmoid(logit + f64::from(head.bias)) as f32);
        outputs.extend(row);
    }
    HeadRun {
        probs,
        hidden: outputs,
        state: State {
            h: h.iter().map(|v| *v as f32).collect(),
            c: c.iter().map(|v| *v as f32).collect(),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::super::lstm::{
        Direction, LstmShape, OwnedWeights, Packed, pack_bias, pack_rows, recurrence, synthetic,
    };
    use super::{GATES, Head, State, head_probability, recurrence_head};

    #[test]
    fn from_the_zero_state_it_is_the_packed_recurrence_with_the_bias_folded_in() {
        let (hidden, steps) = (8, 9);
        let w = OwnedWeights::synthetic(4, hidden, 11, Direction::Forward);
        let w_hh = pack_rows(&w.w_hh, hidden, hidden);
        let bias = pack_bias(&w.b_ih, &w.b_hh, hidden);
        let gates = synthetic(steps * GATES * hidden, 12, 1.0);
        let folded: Vec<f32> = gates
            .chunks_exact(GATES * hidden)
            .flat_map(|row| row.iter().zip(&bias).map(|(g, b)| g + b))
            .collect();
        let head_w = synthetic(hidden, 13, 0.5);
        let head = Head {
            weights: &head_w,
            bias: 0.1,
        };
        let run = recurrence_head(&folded, &w_hh, head, &State::zeros(hidden));
        let shape = LstmShape {
            batch: 1,
            steps,
            input: 4,
            hidden,
        };
        let packed = Packed {
            gates: &gates,
            stride: GATES * hidden,
            w_hh: &w_hh,
            bias: &bias,
        };
        let want = recurrence(packed, &[steps as u32], shape, Direction::Forward);
        for (a, b) in run.hidden.iter().zip(&want) {
            assert!((a - b).abs() < 1e-6, "{a} vs {b}");
        }
        for (step, p) in run.probs.iter().enumerate() {
            let h = &run.hidden[step * hidden..][..hidden];
            assert!((p - head_probability(h, head)).abs() < 1e-6);
        }
        assert_eq!(run.state.h, run.hidden[(steps - 1) * hidden..]);
    }

    #[test]
    fn no_steps_return_the_given_state() {
        let hidden = 4;
        let w_hh = vec![0.0; GATES * hidden * hidden];
        let head = Head {
            weights: &[1.0; 4],
            bias: 0.0,
        };
        let state = State {
            h: vec![0.5; 4],
            c: vec![-0.25; 4],
        };
        let run = recurrence_head(&[], &w_hh, head, &state);
        assert!(run.probs.is_empty());
        assert_eq!(run.state, state);
        assert_eq!(State::from_words(&state.to_words()), state);
    }
}
