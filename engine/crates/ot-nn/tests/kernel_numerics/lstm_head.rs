//! `nlstm_recurrence_head` in the kernel's arithmetic: the recurrence as `nlstm_recurrence` adds
//! it (FP32, [`kernel_dot`]) with the bias already in the gates, the initial state taken from
//! `state_in`, and the speech head over the FP32 hidden vector: 32 lane sums of
//! `relu(h[k]) · w[k]` over float4 groups `lane, lane + 32, …` (FMA chains in input order), the
//! butterfly over offsets 16, 8, 4, 2, 1, then `sigmoid(sum + bias)`.
//!
//! Planted, each a bug a port could carry or the kernel had before K1 and K3: the head read from
//! the FP16 output `nlstm_recurrence` writes (the plan's section 2: over the VAD's 1e-4 bar), the
//! head without its ReLU, and the initial state ignored (zero, as `nlstm_recurrence` starts).

use ot_nn::reference::lstm::{GATES, synthetic};
use ot_nn::reference::lstm_head::{Head, State, recurrence_head};

use crate::lstm::{kernel_dot, sigmoid};
use crate::{compare_fp32, fails_by_margin, passes};

const KERNEL: &str = "nlstm_recurrence_head";

/// Silero v6's hidden width.
const HIDDEN: usize = 128;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Defect {
    None,
    Fp16Head,
    NoRelu,
    ZeroState,
}

/// The head as the kernel's warp adds it.
fn kernel_head(h: &[f32], w: &[f32], bias: f32, relu: bool) -> f32 {
    let groups = h.len() / 4;
    let mut lanes = [0.0f32; 32];
    for (lane, acc) in lanes.iter_mut().enumerate() {
        let mut group = lane;
        while group < groups {
            for k in 4 * group..4 * group + 4 {
                let v = if relu { h[k].max(0.0) } else { h[k] };
                *acc = v.mul_add(w[k], *acc);
            }
            group += 32;
        }
    }
    for offset in [16, 8, 4, 2, 1] {
        let before = lanes;
        for (lane, value) in lanes.iter_mut().enumerate() {
            *value = before[lane] + before[lane ^ offset];
        }
    }
    sigmoid(lanes[0] + bias)
}

/// One run as the kernel computes it: the probabilities and the final state.
fn emulate(
    gates: &[f32],
    w_hh: &[f32],
    head: Head<'_>,
    state: &State,
    defect: Defect,
) -> (Vec<f32>, State) {
    let hidden = state.h.len();
    let (mut h, mut c) = if defect == Defect::ZeroState {
        (vec![0.0f32; hidden], vec![0.0f32; hidden])
    } else {
        (state.h.clone(), state.c.clone())
    };
    let mut probs = Vec::new();
    for gx in gates.chunks_exact(GATES * hidden) {
        let mut next = vec![0.0f32; hidden];
        for (u, value) in next.iter_mut().enumerate() {
            let mut pre = [0.0f32; GATES];
            for (g, p) in pre.iter_mut().enumerate() {
                let col = u * GATES + g;
                *p = gx[col] + kernel_dot(&h, &w_hh[col * hidden..(col + 1) * hidden]);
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
        let seen: Vec<f32> = if defect == Defect::Fp16Head {
            h.iter().map(|v| half::f16::from_f32(*v).to_f32()).collect()
        } else {
            h.clone()
        };
        probs.push(kernel_head(
            &seen,
            head.weights,
            head.bias,
            defect != Defect::NoRelu,
        ));
    }
    (probs, State { h, c })
}

/// Silero-sized synthetic inputs: gates with the bias folded in, packed `W_hh`, the head, and a
/// warm state (what a chained run starts from).
struct Inputs {
    gates: Vec<f32>,
    w_hh: Vec<f32>,
    head: Vec<f32>,
    state: State,
}

fn inputs(steps: usize, seed: u32) -> Inputs {
    Inputs {
        gates: synthetic(steps * GATES * HIDDEN, seed, 2.0),
        w_hh: synthetic(
            GATES * HIDDEN * HIDDEN,
            seed + 1,
            2.0 / (HIDDEN as f64).sqrt(),
        ),
        head: synthetic(HIDDEN, seed + 2, 1.0),
        state: State {
            h: synthetic(HIDDEN, seed + 3, 0.9),
            c: synthetic(HIDDEN, seed + 4, 2.0),
        },
    }
}

const BIAS: f32 = -0.3;

#[test]
fn the_head_passes_and_fp16_hidden_relu_and_state_defects_fail() {
    let x = inputs(600, 91);
    let head = Head {
        weights: &x.head,
        bias: BIAS,
    };
    let want = recurrence_head(&x.gates, &x.w_hh, head, &x.state);
    let (got, state) = emulate(&x.gates, &x.w_hh, head, &x.state, Defect::None);
    passes(KERNEL, &compare_fp32(&got, &want.probs));
    let mut final_state = state.h.clone();
    final_state.extend(&state.c);
    let mut want_state = want.state.h.clone();
    want_state.extend(&want.state.c);
    let state_error = final_state
        .iter()
        .zip(&want_state)
        .map(|(a, b)| (a - b).abs())
        .fold(0.0f32, f32::max);
    assert!(state_error < 1e-5, "final state off by {state_error}");
    for (defect, what) in [
        (
            Defect::Fp16Head,
            "head read from nlstm_recurrence's FP16 output",
        ),
        (Defect::NoRelu, "head without its ReLU"),
        (Defect::ZeroState, "initial state ignored"),
    ] {
        let (values, _) = emulate(&x.gates, &x.w_hh, head, &x.state, defect);
        fails_by_margin(KERNEL, &compare_fp32(&values, &want.probs), what);
    }
}

#[test]
fn the_fp16_hidden_misses_the_vad_bar_and_the_fp32_head_meets_it() {
    // The VAD's contract: every probability within 1e-4 of faster-whisper's
    // (`mp.silero-vad.*`). Here against the f64 reference, at Silero's width.
    let x = inputs(2000, 7);
    let head = Head {
        weights: &x.head,
        bias: BIAS,
    };
    let want = recurrence_head(&x.gates, &x.w_hh, head, &State::zeros(HIDDEN));
    let worst = |defect| {
        let (got, _) = emulate(&x.gates, &x.w_hh, head, &State::zeros(HIDDEN), defect);
        got.iter()
            .zip(&want.probs)
            .map(|(a, b)| (a - b).abs())
            .fold(0.0f32, f32::max)
    };
    let (fp32, fp16) = (worst(Defect::None), worst(Defect::Fp16Head));
    eprintln!("max |dp|: FP32 head {fp32:.3e}, FP16 hidden {fp16:.3e}");
    assert!(fp32 <= 1e-5, "the FP32 head is {fp32} from the reference");
    assert!(fp16 > 1e-4, "the FP16 hidden stays within the bar ({fp16})");
}

#[test]
fn chained_runs_give_the_bits_of_one_long_run() {
    // K3: a growing scan runs block after block, each from the state the previous one wrote.
    let x = inputs(300, 33);
    let head = Head {
        weights: &x.head,
        bias: BIAS,
    };
    let start = State::zeros(HIDDEN);
    let (long, long_state) = emulate(&x.gates, &x.w_hh, head, &start, Defect::None);
    let chained = |defect| {
        let (mut probs, mut state) = (Vec::new(), start.clone());
        for rows in [1, 128, 171] {
            let take = rows * GATES * HIDDEN;
            let at = probs.len() * GATES * HIDDEN;
            let (p, next) = emulate(&x.gates[at..at + take], &x.w_hh, head, &state, defect);
            probs.extend(p);
            state = next;
        }
        (probs, state)
    };
    let (probs, state) = chained(Defect::None);
    let bits = |v: &[f32]| v.iter().map(|x| x.to_bits()).collect::<Vec<_>>();
    assert_eq!(bits(&probs), bits(&long), "chained probabilities differ");
    assert_eq!(state, long_state, "chained final state differs");
    // Starting each block from zero, as `nlstm_recurrence` does, is not the long run.
    let (restarted, _) = chained(Defect::ZeroState);
    let differing = restarted
        .iter()
        .zip(&long)
        .filter(|(a, b)| a.to_bits() != b.to_bits())
        .count();
    assert!(differing > 0, "restarting each block changed nothing");
}
