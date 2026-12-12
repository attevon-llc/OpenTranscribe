//! `nlstm_recurrence` in the kernel's arithmetic: FP32 throughout, each recurrent dot product as
//! 16 lane sums over float4 groups `lane, lane + 16, …` (FMA chains in input order) added by the
//! butterfly over offsets 8, 4, 2, 1, the pre-activation `(x + h·W_hhᵀ) + bias`, the hidden output
//! rounded once to FP16. Planted, each a bug a port could carry: the packed gates read in another
//! order (`i, f, o, g`), the reverse direction run forward, the reverse direction started at the
//! padded end instead of the item's last position, and `b_hh` left out of the bias.

use ot_nn::reference::lstm::{
    Direction, GATES, LstmShape, OwnedWeights, Packed, pack_bias, pack_rows, recurrence, synthetic,
};
use ot_whisper::parity::Scale;

use crate::{compare_halves, fails_by_margin, passes};

const KERNEL: &str = "nlstm_recurrence";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Defect {
    None,
    GateOrder,
    ReverseNotReversed,
    ReverseFromPaddedEnd,
}

/// One recurrent sum as the kernel adds it.
pub(crate) fn kernel_dot(h: &[f32], w: &[f32]) -> f32 {
    let groups = h.len() / 4;
    let mut lanes = [0.0f32; 16];
    for (lane, acc) in lanes.iter_mut().enumerate() {
        let mut group = lane;
        while group < groups {
            for k in 4 * group..4 * group + 4 {
                *acc = h[k].mul_add(w[k], *acc);
            }
            group += 16;
        }
    }
    for offset in [8, 4, 2, 1] {
        let before = lanes;
        for (lane, value) in lanes.iter_mut().enumerate() {
            *value = before[lane] + before[lane ^ offset];
        }
    }
    lanes[0]
}

pub(crate) fn sigmoid(x: f32) -> f32 {
    1.0 / (1.0 + (-x).exp())
}

/// One direction `[batch][steps][H]` as the kernel computes it.
fn emulate(
    packed: Packed<'_>,
    lens: &[u32],
    shape: LstmShape,
    direction: Direction,
    defect: Defect,
) -> Vec<f32> {
    let LstmShape { steps, hidden, .. } = shape;
    let mut out = vec![0.0f32; shape.batch * steps * hidden];
    for (b, len) in lens.iter().enumerate() {
        let len = (*len as usize).min(steps);
        let (mut h, mut c) = (vec![0.0f32; hidden], vec![0.0f32; hidden]);
        for s in 0..len {
            let t = match (direction, defect) {
                (Direction::Forward, _) | (_, Defect::ReverseNotReversed) => s,
                (_, Defect::ReverseFromPaddedEnd) => steps - 1 - s,
                _ => len - 1 - s,
            };
            let gx = &packed.gates[(b * steps + t) * packed.stride..];
            let mut next = vec![0.0f32; hidden];
            for (u, value) in next.iter_mut().enumerate() {
                let mut pre = [0.0f32; GATES];
                for (g, p) in pre.iter_mut().enumerate() {
                    let col = u * GATES + g;
                    let rec = kernel_dot(&h, &packed.w_hh[col * hidden..(col + 1) * hidden]);
                    *p = (gx[col] + rec) + packed.bias[col];
                }
                let (g_at, o_at) = if defect == Defect::GateOrder {
                    (3, 2)
                } else {
                    (2, 3)
                };
                let (i, f, g, o) = (
                    sigmoid(pre[0]),
                    sigmoid(pre[1]),
                    pre[g_at].tanh(),
                    sigmoid(pre[o_at]),
                );
                c[u] = f * c[u] + i * g;
                *value = o * c[u].tanh();
            }
            h = next;
            out[(b * steps + t) * hidden..][..hidden].copy_from_slice(&h);
        }
    }
    out
}

#[test]
fn the_recurrence_passes_and_gate_order_reversal_and_bias_defects_fail() {
    let shape = LstmShape {
        batch: 3,
        steps: 24,
        input: 8,
        hidden: 384,
    };
    let lens = [24u32, 15, 1];
    let mut got = Vec::new();
    let mut want = Vec::new();
    let mut planted: Vec<(Defect, Vec<f32>)> = Vec::new();
    for direction in Direction::BOTH {
        let w = OwnedWeights::synthetic(shape.input, shape.hidden, 77, direction);
        let gates = synthetic(shape.batch * shape.steps * GATES * shape.hidden, 78, 1.5);
        let w_hh = pack_rows(&w.w_hh, shape.hidden, shape.hidden);
        let bias = pack_bias(&w.b_ih, &w.b_hh, shape.hidden);
        let packed = Packed {
            gates: &gates,
            stride: GATES * shape.hidden,
            w_hh: &w_hh,
            bias: &bias,
        };
        want.extend(recurrence(packed, &lens, shape, direction));
        got.extend(emulate(packed, &lens, shape, direction, Defect::None));
        let without_b_hh = pack_bias(&w.b_ih, &vec![0.0; w.b_hh.len()], shape.hidden);
        let defects = [
            (Defect::GateOrder, packed),
            (Defect::ReverseNotReversed, packed),
            (Defect::ReverseFromPaddedEnd, packed),
            (
                Defect::None,
                Packed {
                    bias: &without_b_hh,
                    ..packed
                },
            ),
        ];
        for (index, (defect, inputs)) in defects.into_iter().enumerate() {
            let values = emulate(inputs, &lens, shape, direction, defect);
            match planted.get_mut(index) {
                Some((_, all)) => all.extend(values),
                None => planted.push((defect, values)),
            }
        }
    }
    let as_written = compare_halves(&got, &want, Scale::Plain);
    eprintln!("{KERNEL} as written: {as_written:?}");
    passes(KERNEL, &as_written);
    for ((_, values), what) in planted.iter().zip([
        "packed gates read as i, f, o, g",
        "reverse direction run forward",
        "reverse direction started at the padded end",
        "b_hh left out of the bias",
    ]) {
        fails_by_margin(KERNEL, &compare_halves(values, &want, Scale::Plain), what);
    }
}
