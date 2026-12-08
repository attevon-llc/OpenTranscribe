//! The stop rules on scripted frames, the attention reduction against a direct two-pass reading
//! of the reference's tensor code, and the shape checks.

use super::*;

const EOT: u32 = 100;
/// Start sequence and `<|notimestamps|>` (special ids), then two forced text tokens.
const PROMPT: [u32; 6] = [101, 102, 103, 104, 7, 8];
const TOKENS: [u32; 5] = [10, 11, 12, 13, 14];

fn empty() -> HeadAttention {
    HeadAttention::default()
}

fn decode<'a>(capture: &'a HeadAttention, generated: &'a [u32]) -> Decode<'a> {
    Decode {
        capture,
        prompt: &PROMPT,
        generated,
        content_frames: 100,
        is_last: false,
        last_attend_frame: AlignAttConfig::default().first_attend_frame(),
        special_from: EOT,
    }
}

/// The rules over `frames`, the most attended frame of each step in turn.
fn scripted(d: &Decode<'_>, ended: bool, frames: &[u32]) -> Decision {
    let first_row = d.prompt.len() - 1;
    judge(d, &AlignAttConfig::default(), ended, |row| {
        frames[row - first_row]
    })
}

#[test]
fn every_token_is_kept_while_the_attention_stays_clear_of_the_end() {
    let c = empty();
    let d = decode(&c, &TOKENS);
    let got = scripted(&d, true, &[10, 20, 30, 40, 50, 60]);
    assert_eq!(got.keep, 5);
    assert_eq!(got.frames, [10, 20, 30, 40, 50]);
    // The step that chose `<|endoftext|>` does not move the attended frame.
    assert_eq!(got.last_attend_frame, 50);
    assert!(!got.rewound);
}

#[test]
fn the_first_token_attending_within_the_threshold_of_the_end_and_all_after_it_are_dropped() {
    let c = empty();
    let d = decode(&c, &TOKENS);
    // 100 frames of audio, threshold 25: frame 75 is too close (100 - 75 <= 25), 74 is not.
    let got = scripted(&d, false, &[10, 74, 75, 20, 30]);
    assert_eq!(got.keep, 2);
    assert_eq!(got.frames, [10, 74]);
    assert_eq!(got.last_attend_frame, 75, "the stopping step still sets it");
}

#[test]
fn the_last_update_stops_only_four_frames_from_the_end_and_never_rewinds() {
    let c = empty();
    let mut d = decode(&c, &TOKENS);
    d.is_last = true;
    d.last_attend_frame = 500;
    let got = scripted(&d, false, &[90, 95, 96, 97, 98]);
    assert_eq!(got.keep, 2, "100 - 96 <= 4");
    assert!(!got.rewound);
}

#[test]
fn a_jump_back_past_the_rewind_threshold_drops_the_update() {
    let c = empty();
    let mut d = decode(&c, &TOKENS);
    d.content_frames = 1000;
    d.last_attend_frame = 300;
    // The first step was fed a special token (the start sequence's last): no rewind, the frame
    // is taken. The second jumps back from 290 to 50, more than 200: everything goes.
    let got = scripted(&d, false, &[290, 50, 60, 70, 80]);
    assert_eq!(
        got,
        Decision {
            keep: 0,
            frames: Vec::new(),
            last_attend_frame: -200,
            rewound: true,
        }
    );
}

#[test]
fn a_jump_back_after_a_special_token_is_followed_not_rewound() {
    let c = empty();
    let prompt = [101, 102, 103, 104];
    let mut d = decode(&c, &TOKENS);
    d.prompt = &prompt;
    d.last_attend_frame = 400;
    let got = scripted(&d, false, &[10, 20, 30, 40, 50]);
    assert_eq!(got.keep, 5);
    assert!(!got.rewound);
    // A text token last fed: the same jump rewinds.
    let forced = [101, 102, 103, 104, 9];
    d.prompt = &forced;
    assert!(scripted(&d, false, &[10, 20, 30, 40, 50]).rewound);
}

#[test]
fn a_decode_cut_by_its_step_limit_keeps_every_token() {
    let c = empty();
    let d = decode(&c, &TOKENS);
    let got = scripted(&d, false, &[10, 20, 30, 40, 50]);
    assert_eq!(got.keep, 5);
    assert_eq!(got.last_attend_frame, 50);
}

/// A capture of `rows` rows, `heads` heads and `frames` frames from a seeded generator.
fn noise(rows: usize, heads: usize, frames: usize, seed: u64) -> HeadAttention {
    let mut state = seed;
    let mut next = || {
        // Knuth's MMIX LCG; the top bits as a probability-like value in (0, 1).
        state = state
            .wrapping_mul(6_364_136_223_846_793_005)
            .wrapping_add(1_442_695_040_888_963_407);
        #[expect(clippy::cast_precision_loss, reason = "24 bits")]
        let v = (state >> 40) as f32 / (1u64 << 24) as f32;
        v + 1e-3
    };
    HeadAttention {
        positions: rows,
        heads,
        frames,
        values: (0..rows * heads * frames).map(|_| next()).collect(),
    }
}

/// The reference's reduction read directly: for row `row`, per head the frames of rows
/// `0..=row` normalised by their mean and population standard deviation over the rows, the
/// newest row median-filtered (reflect padding, width 7), the mean over heads, the first maximum
/// over the first `content` frames.
fn two_pass(c: &HeadAttention, row: usize, content: usize) -> u32 {
    let n = row + 1;
    let mut score = vec![0.0f64; content];
    for h in 0..c.heads {
        let z: Vec<f64> = (0..c.frames)
            .map(|f| {
                let col: Vec<f64> = (0..n).map(|r| f64::from(c.row(r, h)[f])).collect();
                let mean = col.iter().sum::<f64>() / n as f64;
                let var = col.iter().map(|v| (v - mean).powi(2)).sum::<f64>() / n as f64;
                (col[row] - mean) / var.sqrt()
            })
            .collect();
        let mut padded = vec![z[3], z[2], z[1]];
        padded.extend(&z);
        let last = z.len() - 1;
        padded.extend([z[last - 1], z[last - 2], z[last - 3]]);
        for (f, s) in score.iter_mut().enumerate() {
            let mut w = padded[f..f + 7].to_vec();
            w.sort_by(|a, b| a.total_cmp(b));
            *s += w[3] / c.heads as f64;
        }
    }
    let mut best = 0;
    for (f, v) in score.iter().enumerate() {
        if *v > score[best] {
            best = f;
        }
    }
    best as u32
}

#[test]
fn the_reduction_is_the_reference_tensor_code_read_directly() {
    for seed in 0..8 {
        let (rows, heads, frames, content) = (24, 3, 60, 41 + seed as usize);
        let c = noise(rows, heads, frames, seed);
        let mut attended = Attended::new(&c, content);
        for row in 3..rows {
            assert_eq!(
                attended.most_attended(row),
                two_pass(&c, row, content),
                "seed {seed}, row {row}"
            );
        }
    }
}

/// Rows of uneven flat levels, so no column has zero spread, and a newest row of `level`
/// everywhere but `plateau`, where it is 0.5.
fn plateau(frames: usize, plateau: std::ops::Range<usize>) -> HeadAttention {
    let rows = 5;
    let mut values = Vec::new();
    for r in 0..rows {
        let level = 0.01 * (r + 1) as f32;
        for f in 0..frames {
            let v = if r == rows - 1 && plateau.contains(&f) {
                0.5
            } else {
                level
            };
            values.push(v);
        }
    }
    HeadAttention {
        positions: rows,
        heads: 1,
        frames,
        values,
    }
}

#[test]
fn a_plateau_survives_the_median_and_its_first_frame_wins() {
    // Frames 40..47: the median of 7 keeps the plateau from frame 40 (3 frames outside, 4 in)
    // to 46, and the first maximum is 40.
    let c = plateau(100, 40..47);
    assert_eq!(Attended::new(&c, 90).most_attended(4), 40);
    // Reflect padding at the start: frames 0..4 are mirrored about frame 0, so frame 0's window
    // is frames 3, 2, 1, 0, 1, 2, 3, all on the plateau.
    let c = plateau(100, 0..4);
    assert_eq!(Attended::new(&c, 90).most_attended(4), 0);
    // A plateau past the audio is cropped away; the frame of most attention among the rest wins.
    let c = plateau(100, 92..99);
    assert!(Attended::new(&c, 80).most_attended(4) < 80);
}

#[test]
fn reflect_mirrors_about_the_edges_without_repeating_them() {
    let at = |f: usize| reflect(f, 10);
    assert_eq!([at(0), at(1), at(2), at(3)], [3, 2, 1, 0]);
    assert_eq!([at(12), at(13), at(14), at(15)], [9, 8, 7, 6]);
}

#[test]
fn a_capture_that_does_not_fit_the_tokens_or_the_audio_is_refused() {
    let c = noise(PROMPT.len() + TOKENS.len(), 1, 50, 1);
    let mut d = decode(&c, &TOKENS);
    d.content_frames = 50;
    let cfg = AlignAttConfig::default();
    // prompt + tokens positions: the decode ended on `<|endoftext|>`.
    assert!(decide(&d, &cfg).is_ok());
    d.generated = &TOKENS[..2];
    assert!(matches!(
        decide(&d, &cfg),
        Err(AlignAttError::Positions { .. })
    ));
    d.generated = &TOKENS;
    d.content_frames = 51;
    assert!(matches!(
        decide(&d, &cfg),
        Err(AlignAttError::Frames { .. })
    ));
    d.content_frames = 0;
    assert!(matches!(
        decide(&d, &cfg),
        Err(AlignAttError::Frames { .. })
    ));
}
