//! Kernel-leg cases of `nlstm_recurrence_head` at Silero's width (128): one launch of 2,048 steps
//! from a warm state against the `f64` reference, then the same steps as three chained launches
//! (K3) against the one launch's bits, probabilities and final state.

use cudakit::cudarc::driver::CudaSlice;
use ot_whisper::kernels::leg::{LegError, LegRow, judge};
use ot_whisper::parity::{ToleranceFile, compare_f32};

use crate::kernels::NnRuntime;
use crate::kernels::lstm::{HeadRecurrence, HeadRun, HeadWeights};
use crate::reference::lstm::{GATES, synthetic};
use crate::reference::lstm_head::{Head, State, recurrence_head};

const HIDDEN: usize = 128;
const STEPS: usize = 2048;
/// The chained launches' lengths, summing to [`STEPS`].
const CHAIN: [usize; 3] = [1, 700, 1347];

/// Both cases.
///
/// # Errors
///
/// A device error.
pub(super) fn rows(
    runtime: &NnRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let gates = synthetic(STEPS * GATES * HIDDEN, 501, 2.0);
    let w_hh = synthetic(GATES * HIDDEN * HIDDEN, 502, 2.0 / (HIDDEN as f64).sqrt());
    let head_w = synthetic(HIDDEN, 503, 1.0);
    let start = State {
        h: synthetic(HIDDEN, 504, 0.9),
        c: synthetic(HIDDEN, 505, 2.0),
    };
    let head = Head {
        weights: &head_w,
        bias: -0.3,
    };
    let want = recurrence_head(&gates, &w_hh, head, &start);

    let mut kernel = HeadRecurrence::load(runtime, HIDDEN)?;
    let weights = HeadWeights::upload(stream, HIDDEN, &w_hh, &head_w, head.bias)?;
    let gates_dev = stream.clone_htod(&gates)?;
    let start_dev = stream.clone_htod(&start.to_words())?;
    let mut probs: CudaSlice<f32> = stream.alloc_zeros(STEPS)?;
    let mut end: CudaSlice<f32> = stream.alloc_zeros(2 * HIDDEN)?;
    kernel.run(
        stream,
        &weights,
        HeadRun {
            gates: &gates_dev.slice(..),
            steps: STEPS,
            state_in: &start_dev.slice(..),
            state_out: &mut end.slice_mut(..),
            probs: &mut probs.slice_mut(..),
        },
    )?;
    let one = stream.clone_dtoh(&probs)?;
    let one_state = stream.clone_dtoh(&end)?;
    let mut rows = vec![judge(
        "nlstm_recurrence_head",
        format!("H {HIDDEN} x {STEPS} steps from a warm state, against the f64 reference"),
        compare_f32(&one, &want.probs)?,
        tolerances,
    )?];

    // Three launches, each from the state the one before wrote, into one probability buffer.
    let mut states = [
        stream.clone_htod(&start.to_words())?,
        stream.alloc_zeros(2 * HIDDEN)?,
    ];
    let mut chained = Vec::with_capacity(STEPS);
    let mut part: CudaSlice<f32> = stream.alloc_zeros(STEPS)?;
    let mut at = 0;
    for (i, steps) in CHAIN.into_iter().enumerate() {
        let (first, second) = states.split_at_mut(1);
        let (from, to) = if i % 2 == 0 {
            (&first[0], &mut second[0])
        } else {
            (&second[0], &mut first[0])
        };
        kernel.run(
            stream,
            &weights,
            HeadRun {
                gates: &gates_dev.slice(at * GATES * HIDDEN..),
                steps,
                state_in: &from.slice(..),
                state_out: &mut to.slice_mut(..),
                probs: &mut part.slice_mut(..),
            },
        )?;
        chained.extend_from_slice(&stream.clone_dtoh(&part.slice(..steps))?);
        at += steps;
    }
    let chained_state = stream.clone_dtoh(&states[CHAIN.len() % 2])?;
    let mut got = chained;
    got.extend(chained_state);
    let mut expected = one;
    expected.extend(one_state);
    rows.push(judge(
        "nlstm_recurrence_head_chained",
        format!(
            "the same steps as launches of {CHAIN:?} carrying the state, against the one \
             launch's probabilities and final state"
        ),
        compare_f32(&got, &expected)?,
        tolerances,
    )?);
    Ok(rows)
}
