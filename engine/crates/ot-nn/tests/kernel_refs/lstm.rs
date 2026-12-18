//! The `nlstm` references against `torch.nn.LSTM(bidirectional=True, batch_first=True)` over
//! `pack_padded_sequence` (`scripts/bench/encoder_oracle/lstm_refs.py`): the layer in PyTorch's layout,
//! and the packed path the device runs (gate rows packed per unit, the projection rounded to FP32,
//! then one recurrence per direction).

use ot_nn::reference::lstm::{
    Direction, GATES, LstmShape, OwnedWeights, Packed, Weights, bilstm, input_projection,
    pack_bias, pack_rows, recurrence,
};
use serde_json::Value;

use crate::check_f16;
use crate::fixtures::{LSTM_REFS, int, lens};
use ot_whisper::parity::Scale;

const NAMES: [&str; 4] = ["w_ih", "w_hh", "b_ih", "b_hh"];

fn shape(case: &Value) -> LstmShape {
    LstmShape {
        batch: int(case, "batch"),
        steps: int(case, "steps"),
        input: int(case, "input"),
        hidden: int(case, "hidden"),
    }
}

/// The stored weights of `case`, direction `d`.
fn stored(case: &str, d: usize) -> OwnedWeights {
    let [w_ih, w_hh, b_ih, b_hh] = NAMES.map(|name| LSTM_REFS.f32s(&format!("{case}.{name}.{d}")));
    OwnedWeights {
        w_ih,
        w_hh,
        b_ih,
        b_hh,
    }
}

/// The device's path: packed rows, the FP32 projection, one recurrence per direction, joined into
/// `[batch · steps][2H]`.
fn packed_path(x: &[f32], lens: &[u32], shape: LstmShape, weights: [Weights<'_>; 2]) -> Vec<f32> {
    let LstmShape {
        batch,
        steps,
        input,
        hidden,
    } = shape;
    let mut out = vec![0.0f32; batch * steps * 2 * hidden];
    for direction in Direction::BOTH {
        let w = weights[direction.index()];
        let gates = input_projection(x, &pack_rows(w.w_ih, hidden, input), batch * steps, input);
        let w_hh = pack_rows(w.w_hh, hidden, hidden);
        let bias = pack_bias(w.b_ih, w.b_hh, hidden);
        let packed = Packed {
            gates: &gates,
            stride: GATES * hidden,
            w_hh: &w_hh,
            bias: &bias,
        };
        let one = recurrence(packed, lens, shape, direction);
        for (row, values) in one.chunks_exact(hidden).enumerate() {
            let at = row * 2 * hidden + direction.index() * hidden;
            out[at..at + hidden].copy_from_slice(values);
        }
    }
    out
}

fn check_case(name: &str, weights: &[OwnedWeights; 2]) {
    let case = LSTM_REFS.case(name);
    let (shape, lens) = (shape(&case), lens(&case));
    let x = LSTM_REFS.f32s(&format!("{name}.x"));
    let torch = LSTM_REFS.f32s(&format!("{name}.out"));
    let views = [weights[0].view(), weights[1].view()];
    let layer = bilstm(&x, &lens, shape, views[0], views[1]);
    check_f16("nlstm_bilstm", name, &layer, &torch, Scale::Plain);
    let device = packed_path(&x, &lens, shape, views);
    check_f16("nlstm_recurrence", name, &device, &torch, Scale::Plain);
    // pad_packed_sequence's padding: every position past an item's length is zero.
    let row = 2 * shape.hidden;
    for (b, len) in lens.iter().enumerate() {
        let padded = &layer[(b * shape.steps + *len as usize) * row..(b + 1) * shape.steps * row];
        assert!(padded.iter().all(|v| *v == 0.0), "{name} item {b}");
    }
}

#[test]
fn the_layer_matches_pytorch_over_packed_lengths() {
    let weights = [stored("small", 0), stored("small", 1)];
    assert_eq!(lens(&LSTM_REFS.case("small")), [9, 5, 1]);
    check_case("small", &weights);
}

#[test]
fn the_layer_matches_pytorch_at_the_gliner_width() {
    let case = LSTM_REFS.case("wide");
    let (shape, seed) = (shape(&case), u32::try_from(int(&case, "seed")).unwrap());
    assert_eq!(shape.hidden, 384);
    let weights =
        Direction::BOTH.map(|d| OwnedWeights::synthetic(shape.input, shape.hidden, seed, d));
    // Both generators drew the same weights (the oracle keeps the first values of each tensor).
    for (d, w) in weights.iter().enumerate() {
        for (name, values) in NAMES.into_iter().zip([&w.w_ih, &w.w_hh, &w.b_ih, &w.b_hh]) {
            let probe = LSTM_REFS.f32s(&format!("wide.probe.{name}.{d}"));
            assert_eq!(
                &values[..probe.len()],
                probe.as_slice(),
                "{name} direction {d}"
            );
        }
    }
    check_case("wide", &weights);
}
