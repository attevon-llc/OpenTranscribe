//! Kernel-leg cases of the `nlstm` area: the recurrence alone from a given projection, at
//! GLiNER's width (384) on the schedules it takes (both directions together, one after the other,
//! several launches per direction, `W_hh` forced to global memory) and at 128, 512 and 768 (whose
//! weights outgrow shared memory); then the whole layer with its input projection plan at
//! gliner-pii-base's shape.

use ot_whisper::kernels::leg::{LegError, LegRow, judge_f16};
use ot_whisper::parity::{Scale, ToleranceFile};

use crate::kernels::NnRuntime;
use crate::kernels::lstm::{BiLstm, BiLstmInputs, BiLstmScratch, BiLstmWeights, WeightsIn};
use crate::reference::lstm::{
    Direction, GATES, LstmShape, OwnedWeights, Packed, bilstm, pack_bias, pack_rows, recurrence,
    synthetic,
};

/// One recurrence case: `(hidden, steps, lens, placements)`.
type Case = (usize, usize, Vec<u32>, &'static [WeightsIn]);

fn recurrence_cases() -> Vec<Case> {
    let any = &WeightsIn::ORDER;
    vec![
        (384, 128, vec![128], any),
        (384, 96, vec![96, 77, 1, 40], any),
        (384, 64, vec![64, 64, 50, 33, 17, 8, 2, 1], any),
        (384, 24, (0..40).map(|i| 24 - (i % 25)).collect(), any),
        (384, 96, vec![96, 77, 1, 40], &[WeightsIn::Global]),
        (128, 50, vec![50, 31, 7], any),
        (512, 40, vec![40, 23], any),
        (768, 32, vec![32, 19], any),
    ]
}

/// The reference of both directions joined into `[rows][2H]`, from the `[rows][8H]` projection.
fn both_directions(
    gates: &[f32],
    weights: &[OwnedWeights; 2],
    lens: &[u32],
    shape: LstmShape,
) -> Vec<f32> {
    let hidden = shape.hidden;
    let mut out = vec![0.0f32; shape.batch * shape.steps * 2 * hidden];
    for direction in Direction::BOTH {
        let d = direction.index();
        let w = &weights[d];
        let (w_hh, bias) = (
            pack_rows(&w.w_hh, hidden, hidden),
            pack_bias(&w.b_ih, &w.b_hh, hidden),
        );
        let packed = Packed {
            gates: &gates[d * GATES * hidden..],
            stride: 2 * GATES * hidden,
            w_hh: &w_hh,
            bias: &bias,
        };
        let one = recurrence(packed, lens, shape, direction);
        for (row, values) in one.chunks_exact(hidden).enumerate() {
            let at = row * 2 * hidden + d * hidden;
            out[at..at + hidden].copy_from_slice(values);
        }
    }
    out
}

/// The weights of a case with `W_ih` rounded to FP16, the device's storage, so the layer row
/// measures arithmetic only.
fn weights(input: usize, hidden: usize, seed: u32) -> [OwnedWeights; 2] {
    Direction::BOTH.map(|d| {
        let mut w = OwnedWeights::synthetic(input, hidden, seed, d);
        for v in &mut w.w_ih {
            *v = half::f16::from_f32(*v).to_f32();
        }
        w
    })
}

fn describe(scratch: &BiLstmScratch, lens: &[u32]) -> String {
    let (shape, schedule) = (scratch.shape(), scratch.schedule());
    format!(
        "H {} x {} steps, lengths {}; tiles of {} x {}, {} per launch, {}, W_hh in {:?}",
        shape.hidden,
        shape.steps,
        if lens.len() > 8 {
            format!("{} items", lens.len())
        } else {
            format!("{lens:?}")
        },
        schedule.tile_rows,
        schedule.tiles,
        schedule.tiles_per_launch,
        if schedule.concurrent {
            "directions together"
        } else {
            "directions in turn"
        },
        schedule.weights
    )
}

/// The recurrence cases, then the layer at gliner-pii-base's shape (input 768, hidden 384,
/// lengths 100 and 63).
///
/// # Errors
///
/// A device error.
pub fn rows(runtime: &NnRuntime, tolerances: &ToleranceFile) -> Result<Vec<LegRow>, LegError> {
    let stream = runtime.stream();
    let layer = BiLstm::load(runtime)?;
    let mut rows = Vec::new();
    for (seed, (hidden, steps, lens, placements)) in (300..).zip(recurrence_cases()) {
        let shape = LstmShape {
            batch: lens.len(),
            steps,
            input: 8,
            hidden,
        };
        let weights = weights(shape.input, hidden, seed);
        let gates = synthetic(shape.batch * steps * 2 * GATES * hidden, seed + 100, 1.5);
        let device_weights = BiLstmWeights::upload(
            stream,
            shape.input,
            hidden,
            [weights[0].view(), weights[1].view()],
        )?;
        let mut scratch = layer.scratch_with(runtime, shape, placements)?;
        stream.memcpy_htod(&gates, scratch.gates_mut())?;
        let (x, lens_dev) = (stream.alloc_zeros::<u16>(1)?, stream.clone_htod(&lens)?);
        let mut out = stream.alloc_zeros::<u16>(shape.batch * steps * 2 * hidden)?;
        let inputs = BiLstmInputs {
            weights: &device_weights,
            x: &x.as_view(),
            lens: &lens_dev.as_view(),
        };
        layer.recur(runtime, inputs, &mut scratch, &mut out.as_view_mut())?;
        rows.push(judge_f16(
            "nlstm_recurrence",
            describe(&scratch, &lens),
            (
                &stream.clone_dtoh(&out)?,
                &both_directions(&gates, &weights, &lens, shape),
            ),
            Scale::Plain,
            tolerances,
        )?);
    }
    rows.push(layer_row(runtime, &layer, tolerances)?);
    Ok(rows)
}

/// The whole layer: FP16 word representations through the projection plan and both
/// recurrences, against the `f64` layer.
fn layer_row(
    runtime: &NnRuntime,
    layer: &BiLstm,
    tolerances: &ToleranceFile,
) -> Result<LegRow, LegError> {
    let stream = runtime.stream();
    let lens = vec![100u32, 63];
    let shape = LstmShape {
        batch: lens.len(),
        steps: 100,
        input: 768,
        hidden: 384,
    };
    let weights = weights(shape.input, shape.hidden, 400);
    let x = ot_whisper::kernels::leg::fp16_values(
        shape.batch * shape.steps * shape.input,
        401,
        1.0,
        0.0,
    );
    let device_weights = BiLstmWeights::upload(
        stream,
        shape.input,
        shape.hidden,
        [weights[0].view(), weights[1].view()],
    )?;
    let mut scratch = layer.scratch(runtime, shape)?;
    let (x_dev, lens_dev) = (
        ot_whisper::kernels::leg::upload(stream, &x)?,
        stream.clone_htod(&lens)?,
    );
    let mut out = stream.alloc_zeros::<u16>(shape.batch * shape.steps * 2 * shape.hidden)?;
    let inputs = BiLstmInputs {
        weights: &device_weights,
        x: &x_dev.as_view(),
        lens: &lens_dev.as_view(),
    };
    layer.launch(runtime, inputs, &mut scratch, &mut out.as_view_mut())?;
    let want = bilstm(&x, &lens, shape, weights[0].view(), weights[1].view());
    judge_f16(
        "nlstm_bilstm",
        format!("input 768, {}", describe(&scratch, &lens)),
        (&stream.clone_dtoh(&out)?, &want),
        Scale::Plain,
        tolerances,
    )
}
