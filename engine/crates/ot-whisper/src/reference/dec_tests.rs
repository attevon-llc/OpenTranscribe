use super::*;
use crate::reference::ops::Attention;

pub(super) use crate::kernels::leg::dec::{fp16_uniform as values, own_history, shared_history};

/// A lane of `groups × width` rows of width 128 (two heads), 2 layers and 12 positions.
pub(super) fn shape(groups: usize, width: usize) -> StepShape {
    StepShape {
        rows: groups * width,
        width,
        lane_rows: groups * width,
        positions: 12,
        d: 128,
        layers: 2,
    }
}

pub(super) struct Rows {
    pub(super) tok: Vec<i32>,
    pub(super) pos: Vec<i32>,
    pub(super) flags: Vec<u32>,
}

impl Rows {
    /// Every row active at `pos[r]`, tokens `tok[r][j] = r + j`.
    pub(super) fn active(shape: &StepShape, pos: &[i32]) -> Self {
        let t = shape.positions;
        Self {
            tok: (0..shape.lane_rows * t)
                .map(|i| (i / t + i % t) as i32)
                .collect(),
            pos: pos.to_vec(),
            flags: vec![flag::ACTIVE; shape.lane_rows],
        }
    }

    pub(super) fn state(&self) -> RowState<'_> {
        RowState {
            tok: &self.tok,
            pos: &self.pos,
            flags: &self.flags,
        }
    }

    /// A call on these rows.
    pub(super) fn call(&self, shape: StepShape, rounding: Rounding, layer: usize) -> StepCall<'_> {
        StepCall {
            rows: self.state(),
            shape,
            rounding,
            layer,
        }
    }
}

#[test]
fn a_row_is_live_only_when_active_not_done_and_inside_its_positions() {
    let s = shape(1, 5);
    let mut rows = Rows::active(&s, &[0, 11, 12, -1, 3]);
    rows.flags[4] |= flag::DONE;
    let live: Vec<Option<usize>> = (0..5).map(|r| live(&rows.state(), &s, r)).collect();
    assert_eq!(live, [Some(0), Some(11), None, None, None]);
    rows.flags[0] = 0;
    assert_eq!(super::live(&rows.state(), &s, 0), None);
}

#[test]
fn embed_rounds_the_sum_zeroes_idle_rows_and_poisons_unknown_tokens() {
    let s = shape(1, 3);
    let mut rows = Rows::active(&s, &[2, 0, 5]);
    rows.flags[1] = 0;
    rows.tok[2 * s.positions + 5] = 99; // outside a 20-token vocabulary
    let (emb, pe) = (values(20 * s.d, 1, 3.0), values(s.positions * s.d, 2, 1.0));
    let mut x = vec![7.0; 3 * s.d];
    embed(&rows.call(s, Rounding::Fp16, 0), &emb, &pe, &mut x);
    let t = usize::try_from(rows.tok[2]).unwrap_or(0); // row 0, position 2: token 2
    for c in 0..s.d {
        assert_eq!(x[c], round_f16(emb[t * s.d + c] + pe[2 * s.d + c]));
    }
    assert!(x[s.d..2 * s.d].iter().all(|v| *v == 0.0));
    assert!(x[2 * s.d..].iter().all(|v| v.is_nan()));
}

#[test]
fn kv_write_fills_only_the_live_rows_current_slot() {
    let s = shape(1, 2);
    let mut rows = Rows::active(&s, &[3, 4]);
    rows.flags[1] |= flag::DONE;
    let qkv = values(2 * 3 * s.d, 3, 1.0);
    let len = s.layers * s.lane_rows * s.positions * s.d;
    let (mut kc, mut vc) = (vec![0.0; len], vec![0.0; len]);
    let mut hist = vec![-1; s.lane_rows * s.positions];
    let mut cache = Cache {
        kc: &mut kc,
        vc: &mut vc,
        hist: &mut hist,
    };
    kv_write(&rows.call(s, Rounding::Fp16, 1), &qkv, &mut cache);
    assert_eq!(hist[3], 0, "the row holds its own newest position");
    assert_eq!(hist.iter().filter(|h| **h != -1).count(), 1);
    let at = s.cache_slot(1, 0, 3);
    assert_eq!(&kc[at..at + s.d], &qkv[s.d..2 * s.d]);
    assert_eq!(&vc[at..at + s.d], &qkv[2 * s.d..3 * s.d]);
    let written = kc.iter().filter(|v| **v != 0.0).count();
    assert_eq!(
        written,
        kc[at..at + s.d].iter().filter(|v| **v != 0.0).count()
    );
}

/// Random keys and values in every cache slot.
pub(super) fn filled_cache(s: &StepShape) -> (Vec<f32>, Vec<f32>) {
    let len = s.layers * s.lane_rows * s.positions * s.d;
    (values(len, 4, 2.0), values(len, 5, 2.0))
}

#[test]
fn fp32_self_attention_is_the_operation_reference_over_the_rows_own_cache() {
    let s = shape(2, 2);
    let rows = Rows::active(&s, &[0, 5, 11, 7]);
    let qkv = values(s.rows * 3 * s.d, 6, 2.0);
    let (kc, vc) = filled_cache(&s);
    let hist = own_history(&s);
    let cache = CacheRef {
        kc: &kc,
        vc: &vc,
        hist: &hist,
    };
    let mut out = vec![0.0; s.rows * s.d];
    self_attn(&rows.call(s, Rounding::Fp32, 1), &qkv, &cache, &mut out);
    for (r, p) in [0usize, 5, 11, 7].into_iter().enumerate() {
        let at = |j| s.cache_slot(1, r, j);
        let k: Vec<f32> = (0..=p)
            .flat_map(|j| kc[at(j)..at(j) + s.d].to_vec())
            .collect();
        let v: Vec<f32> = (0..=p)
            .flat_map(|j| vc[at(j)..at(j) + s.d].to_vec())
            .collect();
        let want = Attention {
            q: &qkv[r * 3 * s.d..r * 3 * s.d + s.d],
            k: &k,
            v: &v,
            d: s.d,
            heads: s.heads(),
        }
        .run(None);
        assert_eq!(&out[r * s.d..(r + 1) * s.d], want.as_slice(), "row {r}");
    }
}

#[test]
fn rows_at_different_positions_in_one_call_equal_separate_calls() {
    let s = shape(1, 4);
    let pos = [9, 0, 4, 11];
    let rows = Rows::active(&s, &pos);
    let qkv = values(s.rows * 3 * s.d, 7, 2.0);
    let (kc, vc) = filled_cache(&s);
    let hist = own_history(&s);
    let cache = CacheRef {
        kc: &kc,
        vc: &vc,
        hist: &hist,
    };
    let mut together = vec![0.0; s.rows * s.d];
    self_attn(
        &rows.call(s, Rounding::Fp16, 0),
        &qkv,
        &cache,
        &mut together,
    );
    for r in 0..s.rows {
        let mut alone = Rows::active(&s, &pos);
        alone.flags.iter_mut().enumerate().for_each(|(i, f)| {
            if i != r {
                *f = 0;
            }
        });
        let mut out = vec![0.0; s.rows * s.d];
        self_attn(&alone.call(s, Rounding::Fp16, 0), &qkv, &cache, &mut out);
        assert_eq!(
            out[r * s.d..(r + 1) * s.d],
            together[r * s.d..(r + 1) * s.d]
        );
    }
}

#[test]
fn history_indexed_attention_equals_attention_over_a_reordered_cache() {
    let s = shape(2, 4);
    let pos = [9, 0, 4, 11, 6, 11, 2, 10];
    let rows = Rows::active(&s, &pos);
    let qkv = values(s.rows * 3 * s.d, 14, 2.0);
    let (kc, vc) = filled_cache(&s);
    let hist = shared_history(&s, &pos);
    assert!(
        (0..s.rows).any(|r| hist[r * s.positions] != r as i32),
        "the table points some rows at others"
    );
    // The same hypotheses copied into each row's own slots: what a cache copy per reorder
    // would hold, which the history table avoids.
    let (mut kc2, mut vc2) = (kc.clone(), vc.clone());
    for layer in 0..s.layers {
        for r in 0..s.rows {
            for j in 0..s.positions {
                let src = usize::try_from(hist[r * s.positions + j]).unwrap_or(r);
                let (from, to) = (s.cache_slot(layer, src, j), s.cache_slot(layer, r, j));
                kc2[to..to + s.d].copy_from_slice(&kc[from..from + s.d]);
                vc2[to..to + s.d].copy_from_slice(&vc[from..from + s.d]);
            }
        }
    }
    let own = own_history(&s);
    let (mut indexed, mut copied) = (vec![0.0; s.rows * s.d], vec![0.0; s.rows * s.d]);
    for (cache, out) in [
        (
            CacheRef {
                kc: &kc,
                vc: &vc,
                hist: &hist,
            },
            &mut indexed,
        ),
        (
            CacheRef {
                kc: &kc2,
                vc: &vc2,
                hist: &own,
            },
            &mut copied,
        ),
    ] {
        self_attn(&rows.call(s, Rounding::Fp16, 1), &qkv, &cache, out);
    }
    assert_eq!(indexed, copied);
}

#[test]
fn a_history_entry_outside_the_lane_reads_nans() {
    let s = shape(1, 2);
    let rows = Rows::active(&s, &[3, 3]);
    let qkv = values(s.rows * 3 * s.d, 15, 2.0);
    let (kc, vc) = filled_cache(&s);
    let mut hist = own_history(&s);
    hist[s.positions + 1] = 9; // row 1, position 1
    let cache = CacheRef {
        kc: &kc,
        vc: &vc,
        hist: &hist,
    };
    let mut out = vec![0.0; s.rows * s.d];
    self_attn(&rows.call(s, Rounding::Fp16, 0), &qkv, &cache, &mut out);
    assert!(out[..s.d].iter().all(|v| v.is_finite()));
    assert!(out[s.d..].iter().all(|v| v.is_nan()));
}

#[test]
fn fp16_attention_rounds_scores_probabilities_and_output() {
    // Two keys whose scores differ by less than an FP16 ulp at 8: rounded, they tie and get
    // one half each; unrounded they do not.
    let q = vec![8.0; HEAD_DIM];
    let k1 = vec![0.125; HEAD_DIM]; // q/8 · k1 = 8
    let mut k2 = k1.clone();
    k2[0] += 1.0 / 2048.0; // + 2^-11, under half an ulp of 8 (2^-8)
    let v1 = vec![1.0; HEAD_DIM];
    let v2 = vec![0.0; HEAD_DIM];
    let keys = [k1.as_slice(), k2.as_slice()];
    let vals = [v1.as_slice(), v2.as_slice()];
    let rounded = attend(&q, keys.into_iter(), vals.into_iter(), Rounding::Fp16, None);
    let exact = attend(&q, keys.into_iter(), vals.into_iter(), Rounding::Fp32, None);
    assert_eq!(rounded[0], 0.5);
    assert!(exact[0] < 0.5);
}

/// One window per slot of turbo's frame count and the test width.
pub(super) fn cross_slots(s: &StepShape, slots: usize, seed: u32) -> (Vec<f32>, XkvLayout) {
    let layout = XkvLayout {
        slots,
        layers: s.layers,
        heads: s.heads(),
        frames: 1500,
        head_dim: HEAD_DIM,
    };
    (values(slots * layout.slot_elements(), seed, 2.0), layout)
}

#[test]
fn fp32_cross_attention_is_the_operation_reference_over_the_groups_window() {
    let s = shape(2, 2);
    let rows = Rows::active(&s, &[0, 1, 2, 3]);
    let q = values(s.rows * s.d, 8, 2.0);
    let (xkv, layout) = cross_slots(&s, 3, 9);
    let xslot = [2, 0];
    let cross = Cross {
        xkv: &xkv,
        layout,
        xslot: &xslot,
    };
    let mut out = vec![0.0; s.rows * s.d];
    cross_attn(&rows.call(s, Rounding::Fp32, 1), &q, &cross, None, &mut out);
    for r in 0..s.rows {
        let slot = usize::try_from(xslot[r / s.width]).unwrap_or(0);
        // The window's K and V `[frames][d]`, unpacked from the slot.
        let unpack = |half| {
            let mut m = vec![0.0; layout.frames * s.d];
            for h in 0..s.heads() {
                let b = layout.head_block(slot, 1, half, h);
                for f in 0..layout.frames {
                    m[f * s.d + h * HEAD_DIM..][..HEAD_DIM]
                        .copy_from_slice(&xkv[b + f * HEAD_DIM..][..HEAD_DIM]);
                }
            }
            m
        };
        let (k, v) = (unpack(Half::K), unpack(Half::V));
        let want = Attention {
            q: &q[r * s.d..(r + 1) * s.d],
            k: &k,
            v: &v,
            d: s.d,
            heads: s.heads(),
        }
        .run(None);
        assert_eq!(&out[r * s.d..(r + 1) * s.d], want.as_slice(), "row {r}");
    }
}

/// The cross-attention of every row of one window's group, with the given rows live and capture
/// on: `(outputs, captured probabilities)`.
fn group_cross(s: StepShape, slots: &[i32], rows: &Rows) -> (Vec<f32>, Vec<f32>) {
    let q = values(s.rows * s.d, 16, 2.0);
    let (xkv, layout) = cross_slots(&s, 2, 17);
    let cross = Cross {
        xkv: &xkv,
        layout,
        xslot: slots,
    };
    let aslot = [0, -1, -1, 1];
    let pitch = 1504;
    let mut align = vec![-1.0; s.lane_rows * s.positions * 2 * pitch];
    let mut capture = Capture {
        aslot: &aslot,
        rows: s.lane_rows,
        stride: 1,
        heads: 2,
        pitch,
        align: &mut align,
    };
    let mut out = vec![0.0; s.rows * s.d];
    cross_attn(
        &rows.call(s, Rounding::Fp16, 1),
        &q,
        &cross,
        Some(&mut capture),
        &mut out,
    );
    (out, align)
}

#[test]
fn w_queries_of_one_group_equal_w_single_query_calls() {
    // Five beams of one window at different positions (one done), against the same five rows
    // as five groups of one row on the same slot.
    let pos = [3, 7, 0, 11, 5];
    let grouped = shape(1, 5);
    let mut rows = Rows::active(&grouped, &pos);
    rows.flags[3] |= flag::DONE;
    rows.flags.iter_mut().for_each(|f| *f |= flag::CAPTURE);
    let together = group_cross(grouped, &[1], &rows);
    let alone = group_cross(shape(5, 1), &[1; 5], &rows);
    assert_eq!(together.0, alone.0);
    assert_eq!(together.1, alone.1);
    assert!(
        together.0[3 * grouped.d..4 * grouped.d]
            .iter()
            .all(|v| *v == 0.0)
    );
}

#[test]
fn capture_writes_the_alignment_heads_of_flagged_capture_rows_only() {
    let s = shape(3, 1);
    let mut rows = Rows::active(&s, &[4, 2, 6]);
    rows.flags[0] |= flag::CAPTURE;
    rows.flags[2] |= flag::CAPTURE; // past the two capture rows
    let q = values(s.rows * s.d, 10, 2.0);
    let (xkv, layout) = cross_slots(&s, 3, 11);
    let xslot = [0, 1, 2];
    let cross = Cross {
        xkv: &xkv,
        layout,
        xslot: &xslot,
    };
    // Layer 1 head 1 is capture head 0; nothing else is captured.
    let aslot = [-1, -1, -1, 0];
    let pitch = 1504;
    let mut align = vec![-1.0; 2 * s.positions * pitch];
    let mut capture = Capture {
        aslot: &aslot,
        rows: 2,
        stride: 1,
        heads: 1,
        pitch,
        align: &mut align,
    };
    let mut out = vec![0.0; s.rows * s.d];
    cross_attn(
        &rows.call(s, Rounding::Fp16, 1),
        &q,
        &cross,
        Some(&mut capture),
        &mut out,
    );
    let line = 4 * pitch; // row 0, position 4, head 0
    let probs = &align[line..line + 1500];
    let sum: f32 = probs.iter().sum();
    assert!(
        (sum - 1.0).abs() < 1e-2,
        "captured probabilities sum to {sum}"
    );
    assert!(probs.iter().all(|p| *p == round_f16(*p) && *p >= 0.0));
    let written = align.iter().filter(|v| **v != -1.0).count();
    assert_eq!(written, 1500, "only row 0's line is written");
}

/// A lane's decode capture: stride `W` puts each group's first row in capture row `g`, one row
/// per group, and the other rows of a group write nothing even when flagged.
#[test]
fn a_stride_of_the_width_captures_each_group_s_first_row_into_its_own_row() {
    let s = shape(3, 2);
    let mut rows = Rows::active(&s, &[4, 2, 6, 1, 3, 5]);
    rows.flags.iter_mut().for_each(|f| *f |= flag::CAPTURE);
    let q = values(s.rows * s.d, 14, 2.0);
    let (xkv, layout) = cross_slots(&s, 3, 15);
    let xslot = [0, 1, 2];
    let cross = Cross {
        xkv: &xkv,
        layout,
        xslot: &xslot,
    };
    let aslot = [-1, -1, -1, 0];
    let pitch = 1504;
    let run = |rows_held: usize, stride: usize| {
        let mut align = vec![-1.0; rows_held * s.positions * pitch];
        let mut capture = Capture {
            aslot: &aslot,
            rows: rows_held,
            stride,
            heads: 1,
            pitch,
            align: &mut align,
        };
        let mut out = vec![0.0; s.rows * s.d];
        cross_attn(
            &rows.call(s, Rounding::Fp16, 1),
            &q,
            &cross,
            Some(&mut capture),
            &mut out,
        );
        align
    };
    let compact = run(s.lane_rows / s.width, s.width);
    let every = run(s.lane_rows, 1);
    for g in 0..3 {
        let p = rows.pos[g * s.width] as usize;
        let at = |row: usize| (row * s.positions + p) * pitch;
        assert_eq!(
            compact[at(g)..at(g) + 1500],
            every[at(g * s.width)..at(g * s.width) + 1500],
            "group {g}"
        );
    }
    let written = compact.iter().filter(|v| **v != -1.0).count();
    assert_eq!(
        written,
        3 * 1500,
        "one line per group, none for the second rows"
    );
}

#[test]
fn a_group_on_a_slot_outside_the_lane_reads_nans() {
    let s = shape(2, 1);
    let rows = Rows::active(&s, &[1, 1]);
    let q = values(s.rows * s.d, 12, 2.0);
    let (xkv, layout) = cross_slots(&s, 1, 13);
    let xslot = [0, 5];
    let cross = Cross {
        xkv: &xkv,
        layout,
        xslot: &xslot,
    };
    let mut out = vec![0.0; s.rows * s.d];
    cross_attn(&rows.call(s, Rounding::Fp16, 0), &q, &cross, None, &mut out);
    assert!(out[..s.d].iter().all(|v| v.is_finite()));
    assert!(out[s.d..].iter().all(|v| v.is_nan()));
}

#[test]
fn advance_moves_live_rows_and_counts_the_step() {
    let flags = [
        flag::ACTIVE,
        flag::ACTIVE | flag::DONE,
        0,
        flag::ACTIVE,
        flag::ACTIVE,
    ];
    let mut pos = [3, 3, 3, 11, 12];
    let mut step = 7;
    advance(&flags, &mut pos, 12, &mut step);
    assert_eq!(pos, [4, 3, 3, 12, 12]);
    assert_eq!(step, 8);
}

#[test]
fn gemv_rounds_each_dot_product_plus_bias_once() {
    let (rows, inputs, outputs) = (3, 64, 5);
    let x = values(rows * inputs, 18, 1.0);
    let w = values(outputs * inputs, 19, 1.0);
    let bias = values(outputs, 20, 4.0);
    for b in [Some(bias.as_slice()), None] {
        let y = gemv(&x, inputs, &w, b);
        assert_eq!(y.len(), rows * outputs);
        for r in 0..rows {
            for o in 0..outputs {
                let mut sum = b.map_or(0.0, |b| f64::from(b[o]));
                for i in 0..inputs {
                    sum += f64::from(x[r * inputs + i]) * f64::from(w[o * inputs + i]);
                }
                assert_eq!(y[r * outputs + o], round_f16(sum as f32), "({r}, {o})");
            }
        }
    }
}
