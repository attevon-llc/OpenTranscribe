//! Token-to-frame alignment from the alignment heads, as CTranslate2 computes it for
//! faster-whisper
//!
//! A port of CTranslate2 4.8.4 `WhisperReplica::align` and `compute_alignments`
//! (`src/models/whisper.cc`), `negative_dtw` (`src/dtw.cc`) and the CPU `MedianFilter`
//! (`src/ops/median_filter_cpu.cc`), which follow `openai/whisper` `timing.py`. faster-whisper
//! 1.2.1 `find_alignment` consumes the result (see [`crate::words`]).
//!
//! Input: the raw (pre-softmax) cross-attention scores of the manifest's alignment heads at
//! every input position of the teacher-forced sequence
//! `sot [lang task] notimestamps text... eot`, for one window. The engine captures them on
//! the device during greedy decoding, which feeds exactly that sequence.
//!
//! 1. crop to `num_frames / 2` encoder frames and softmax over them;
//! 2. normalise every (head, frame) column over the input positions (layer norm, eps 0);
//! 3. median filter (width 7, reflected edges) over frames;
//! 4. mean over heads; keep the rows from `notimestamps` to the last text token;
//! 5. DTW on the negated matrix.
//!
//! CTranslate2 runs steps 1–4 on FP16 tensors on the GPU; [`Rounding::Fp16`] rounds at the
//! same points so ties fall the same way.

use half::f16;

use crate::config::ENCODER_POSITIONS;

/// Frames per second of the encoder output (20 ms)
pub const TOKENS_PER_SECOND: f64 = 50.0;
/// faster-whisper's `median_filter_width`
pub const MEDIAN_WIDTH: usize = 7;

/// Where intermediate values are rounded
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rounding {
    /// Round to FP16 after every step, as CTranslate2's FP16 GPU path stores them
    Fp16,
    /// Keep FP32 throughout, as its CPU path does
    Fp32,
}

impl Rounding {
    fn r(self, v: f32) -> f32 {
        match self {
            Self::Fp16 => f16::from_f32(v).to_f32(),
            Self::Fp32 => v,
        }
    }
}

/// One window's captured scores: `[rows][heads][ENCODER_POSITIONS]`, raw `q.k / 8`
#[derive(Debug, Clone)]
pub struct HeadScores<'a> {
    /// The scores
    pub scores: &'a [f32],
    /// Input positions captured: start sequence, notimestamps, text tokens, eot
    pub rows: usize,
    /// Alignment heads
    pub heads: usize,
}

/// The alignment of one window: the DTW path as `(text index, time index)` pairs
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Alignment {
    /// Row of each path step (-1 never occurs on a finite path but is kept for parity)
    pub text_indices: Vec<i64>,
    /// Encoder frame of each path step
    pub time_indices: Vec<i64>,
}

/// Steps 1–4: the `[text + 1, frames]` matrix DTW runs on, or `None` when no frame is left
///
/// `sot_len` is the start sequence length (`sot [lang task]`), `text_len` the text tokens,
/// `num_frames` the mel frames faster-whisper passes (`ceil(duration) * 100`).
///
/// # Panics
///
/// When `s.scores` is shorter than `rows * heads * 1500` or `rows < sot_len + text_len + 2`
pub fn alignment_matrix(
    s: &HeadScores<'_>,
    sot_len: usize,
    text_len: usize,
    num_frames: usize,
    rounding: Rounding,
) -> Option<Vec<f32>> {
    let cols = (num_frames / 2).min(ENCODER_POSITIONS);
    if cols == 0 {
        return None;
    }
    let (rows, heads) = (s.rows, s.heads);
    assert!(rows >= sot_len + text_len + 2, "too few captured rows");
    assert!(s.scores.len() >= rows * heads * ENCODER_POSITIONS);
    let at = |i: usize, h: usize| (i * heads + h) * ENCODER_POSITIONS;
    // 1. cropped softmax, [head][row][col]
    let mut p = vec![0f32; heads * rows * cols];
    for h in 0..heads {
        for i in 0..rows {
            let src = &s.scores[at(i, h)..at(i, h) + cols];
            let m = src.iter().copied().fold(f32::NEG_INFINITY, f32::max);
            let sum: f32 = src.iter().map(|&v| (v - m).exp()).sum();
            let dst = &mut p[(h * rows + i) * cols..(h * rows + i + 1) * cols];
            for (d, &v) in dst.iter_mut().zip(src) {
                *d = rounding.r((v - m).exp() / sum);
            }
        }
    }
    // 2. layer norm over rows, per (head, col)
    for h in 0..heads {
        for j in 0..cols {
            let col = |i: usize| (h * rows + i) * cols + j;
            let mean = (0..rows).map(|i| p[col(i)]).sum::<f32>() / rows as f32;
            let var = (0..rows).map(|i| (p[col(i)] - mean).powi(2)).sum::<f32>() / rows as f32;
            let inv = 1.0 / var.sqrt();
            for i in 0..rows {
                p[col(i)] = rounding.r((p[col(i)] - mean) * inv);
            }
        }
    }
    // 3. median filter over cols, 4. mean over heads
    let mut mean = vec![0f32; rows * cols];
    for h in 0..heads {
        for i in 0..rows {
            let row = &p[(h * rows + i) * cols..(h * rows + i + 1) * cols];
            let filtered = median_filter(row, MEDIAN_WIDTH);
            for (m, v) in mean[i * cols..(i + 1) * cols].iter_mut().zip(filtered) {
                *m += rounding.r(v);
            }
        }
    }
    let first = sot_len;
    let n = text_len + 1;
    Some(
        mean[first * cols..(first + n) * cols]
            .iter()
            .map(|&v| rounding.r(v / heads as f32))
            .collect(),
    )
}

/// CTranslate2's CPU median filter: reflected edges, and a pass-through when the row is not
/// longer than half the width
pub fn median_filter(row: &[f32], width: usize) -> Vec<f32> {
    let depth = row.len() as isize;
    let rank = (width / 2) as isize;
    if depth <= rank {
        return row.to_vec();
    }
    let mut window = vec![0f32; width];
    (0..depth)
        .map(|j| {
            for k in -rank..=rank {
                let mut read = (j + k).abs();
                if read >= depth {
                    read = depth - (read - depth) - 2;
                }
                window[(k + rank) as usize] = row[read as usize];
            }
            window.sort_by(f32::total_cmp);
            window[rank as usize]
        })
        .collect()
}

/// `negative_dtw` on a row-major `[n, m]` matrix: the cheapest monotone path through `-x`,
/// with CTranslate2's tie rule (diagonal only when strictly cheapest, then up, else left)
pub fn negative_dtw(x: &[f32], n: usize, m: usize) -> Alignment {
    let w = m + 1;
    let mut cost = vec![f32::INFINITY; (n + 1) * w];
    let mut trace = vec![-1i8; (n + 1) * w];
    cost[0] = 0.0;
    for j in 1..=m {
        for i in 1..=n {
            let (c0, c1, c2) = (
                cost[(i - 1) * w + j - 1],
                cost[(i - 1) * w + j],
                cost[i * w + j - 1],
            );
            let (c, t) = if c0 < c1 && c0 < c2 {
                (c0, 0)
            } else if c1 < c0 && c1 < c2 {
                (c1, 1)
            } else {
                (c2, 2)
            };
            cost[i * w + j] = -x[(i - 1) * m + (j - 1)] + c;
            trace[i * w + j] = t;
        }
    }
    trace[..w].fill(2);
    for i in 0..=n {
        trace[i * w] = 1;
    }
    let (mut i, mut j) = (n, m);
    let (mut text, mut time) = (vec![], vec![]);
    while i > 0 || j > 0 {
        text.push(i as i64 - 1);
        time.push(j as i64 - 1);
        match trace[i * w + j] {
            0 => {
                i -= 1;
                j -= 1;
            }
            1 => i -= 1,
            _ => j -= 1,
        }
    }
    text.reverse();
    time.reverse();
    Alignment {
        text_indices: text,
        time_indices: time,
    }
}

/// faster-whisper `find_alignment`'s jump times: the frame (in seconds) at which each row
/// of the path starts
pub fn jump_times(a: &Alignment) -> Vec<f64> {
    let mut out = vec![];
    for k in 0..a.text_indices.len() {
        if k == 0 || a.text_indices[k] != a.text_indices[k - 1] {
            out.push(a.time_indices[k] as f64 / TOKENS_PER_SECOND);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(serde::Deserialize)]
    struct DtwCase {
        n: usize,
        m: usize,
        x: Vec<f32>,
        text_indices: Vec<i64>,
        time_indices: Vec<i64>,
    }

    #[derive(serde::Deserialize)]
    struct MedianCase {
        width: usize,
        row: Vec<f32>,
        out: Vec<f32>,
    }

    #[derive(serde::Deserialize)]
    struct Fixture {
        dtw: Vec<DtwCase>,
        median: Vec<MedianCase>,
    }

    fn fixture() -> Fixture {
        let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/timing.json");
        crate::error::read_json(&p).expect("tests/fixtures/timing.json")
    }

    #[test]
    fn dtw_matches_the_reference() {
        for (k, c) in fixture().dtw.iter().enumerate() {
            let a = negative_dtw(&c.x, c.n, c.m);
            assert_eq!(a.text_indices, c.text_indices, "case {k} text");
            assert_eq!(a.time_indices, c.time_indices, "case {k} time");
        }
    }

    #[test]
    fn median_matches_the_reference() {
        for (k, c) in fixture().median.iter().enumerate() {
            assert_eq!(median_filter(&c.row, c.width), c.out, "case {k}");
        }
    }

    #[test]
    fn dtw_follows_the_cheap_diagonal() {
        // 3 tokens x 6 frames, token i attends to frames 2i and 2i + 1
        let (n, m) = (3, 6);
        let x: Vec<f32> = (0..n * m)
            .map(|k| if (k % m) / 2 == k / m { 1.0 } else { -1.0 })
            .collect();
        let a = negative_dtw(&x, n, m);
        assert_eq!(a.text_indices, vec![0, 0, 1, 1, 2, 2]);
        assert_eq!(a.time_indices, vec![0, 1, 2, 3, 4, 5]);
        assert_eq!(jump_times(&a), vec![0.0, 0.04, 0.08]);
    }

    #[test]
    fn matrix_recovers_a_planted_alignment() {
        // sot, en, transcribe, notimestamps, 3 text tokens, eot: 8 rows, 2 heads; text token
        // k attends to frames 20k..20k+19, so its row in the matrix peaks there
        let (rows, heads, sot_len, text_len) = (8, 2, 3, 3);
        let mut scores = vec![0f32; rows * heads * ENCODER_POSITIONS];
        for i in 0..rows {
            for h in 0..heads {
                let peak = 20 * i.saturating_sub(sot_len + 1);
                for j in peak..peak + 20 {
                    scores[(i * heads + h) * ENCODER_POSITIONS + j] = 8.0;
                }
            }
        }
        let s = HeadScores {
            scores: &scores,
            rows,
            heads,
        };
        assert!(alignment_matrix(&s, sot_len, text_len, 1, Rounding::Fp16).is_none());
        let m = alignment_matrix(&s, sot_len, text_len, 200, Rounding::Fp16).expect("matrix");
        let cols = 100;
        assert_eq!(m.len(), (text_len + 1) * cols);
        let a = negative_dtw(&m, text_len + 1, cols);
        let jt = jump_times(&a);
        assert_eq!(jt.len(), text_len + 1);
        // row 0 (notimestamps) and row 1 (first text token) share frames 0..19
        assert!(
            jt[2] >= 0.38 && jt[2] <= 0.42,
            "second text token at {}",
            jt[2]
        );
        assert!(
            jt[3] >= 0.78 && jt[3] <= 0.82,
            "third text token at {}",
            jt[3]
        );
    }
}
