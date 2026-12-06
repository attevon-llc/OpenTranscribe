//! `nspan_first_subtoken` (a copy) and `nspan_markerv0` (FP32 `a + b + bias`, ReLU, one FP16
//! rounding) in the kernels' arithmetic. Planted: the gather one row off; the span's end word
//! taken at its start; the bias left out; the ReLU left out; spans past the text not zeroed.

use ot_nn::reference::span::{MarkerShape, first_subtoken, markerv0};
use ot_whisper::parity::Scale;

use crate::{compare_halves, fails_by_margin, passes, values};

fn gather(x: &[f32], index: &[i32], d: usize, shift: i32) -> Vec<f32> {
    let shifted: Vec<i32> = index
        .iter()
        .map(|&i| if i < 0 { i } else { i + shift })
        .collect();
    first_subtoken(x, &shifted, d)
}

#[test]
fn the_gather_is_exact_and_a_row_off_fails() {
    let (rows, d) = (300, 64);
    let x = values(rows * d, 41, 2.0, 0.0);
    let index: Vec<i32> = (0..120)
        .map(|i| if i % 5 == 0 { -1 } else { (i * 7) % 299 })
        .collect();
    let want = first_subtoken(&x, &index, d);
    let kernel = "nspan_first_subtoken";
    passes(
        kernel,
        &compare_halves(&gather(&x, &index, d, 0), &want, Scale::Plain),
    );
    fails_by_margin(
        kernel,
        &compare_halves(&gather(&x, &index, d, 1), &want, Scale::Plain),
        "one row off",
    );
}

#[derive(Clone, Copy)]
enum Defect {
    None,
    EndAtStart,
    NoBias,
    NoRelu,
    PastTheText,
}

/// `a`, `b`, `bias` and the lengths of one call.
type Inputs<'a> = (&'a [f32], &'a [f32], &'a [f32], &'a [u32]);

/// The kernel's arithmetic: `(a + b) + bias` in FP32, ReLU, rounded to FP16.
fn emulate((a, b, bias, lens): Inputs<'_>, s: MarkerShape, defect: Defect) -> Vec<f32> {
    let MarkerShape {
        rows,
        words,
        max_width,
        wide,
    } = s;
    let mut out = vec![0.0f32; rows * words * max_width * wide];
    for r in 0..rows {
        let len = (lens[r] as usize).min(words);
        for start in 0..words {
            for k in 0..max_width {
                let inside = start + k < len;
                if !inside && !matches!(defect, Defect::PastTheText) {
                    continue;
                }
                let end = match defect {
                    Defect::EndAtStart => start,
                    _ => (start + k).min(words - 1),
                };
                let at = ((r * words + start) * max_width + k) * wide;
                for j in 0..wide {
                    let mut v = a[(r * words + start) * wide + j] + b[(r * words + end) * wide + j];
                    if !matches!(defect, Defect::NoBias) {
                        v += bias[j];
                    }
                    if !matches!(defect, Defect::NoRelu) {
                        v = v.max(0.0);
                    }
                    out[at + j] = half::f16::from_f32(v).to_f32();
                }
            }
        }
    }
    out
}

#[test]
fn the_span_sum_passes_and_each_planted_defect_fails() {
    let shape = MarkerShape {
        rows: 3,
        words: 24,
        max_width: 12,
        wide: 256,
    };
    let per_word = shape.rows * shape.words * shape.wide;
    let (a, b) = (
        values(per_word, 42, 2.0, 0.0),
        values(per_word, 43, 2.0, 0.0),
    );
    let bias = values(shape.wide, 44, 1.0, 0.0);
    let lens = [24u32, 9, 1];
    let want = markerv0(&a, &b, &bias, &lens, shape);
    let kernel = "nspan_markerv0";
    let run = |defect| emulate((&a, &b, &bias, &lens), shape, defect);
    passes(
        kernel,
        &compare_halves(&run(Defect::None), &want, Scale::Plain),
    );
    for (defect, what) in [
        (Defect::EndAtStart, "the end word taken at the start"),
        (Defect::NoBias, "the bias left out"),
        (Defect::NoRelu, "the ReLU left out"),
        (Defect::PastTheText, "spans past the text not zeroed"),
    ] {
        fails_by_margin(
            kernel,
            &compare_halves(&run(defect), &want, Scale::Plain),
            what,
        );
    }
}
