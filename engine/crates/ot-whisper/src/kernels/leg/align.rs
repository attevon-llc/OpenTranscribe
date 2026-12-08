//! Kernel-leg cases of the `walign` area and of `wsearch_token_prob`, against
//! [`crate::reference::align`] in FP16 arithmetic.
//!
//! - `walign_post` (through `walign_norm`): three items of turbo's six alignment heads with the
//!   lane arena's 1,504-element pitch: a full window, a cropped one (one head of one token
//!   attending only past its frames, which the head mean leaves out), and one of three frames
//!   (the median filter passes it through); then the same items without the normalisation and
//!   with the width-3 filter (CrisperWhisper's word timing), `walign_norm` not launched.
//! - `wsearch_token_prob`: forced rows replayed to their end, every probability against the
//!   reference's.

use std::sync::Arc;

use cudakit::cudarc::driver::CudaStream;
use half::f16;

use super::lane_image::LaneImage;
use super::search::Device;
use super::{LegError, LegRow, fp16_values, judge_f16, magnitudes};
use crate::kernels::WhisperRuntime;
use crate::kernels::search::align::{AlignBatch, AlignGeometry, encode_items, pack};
use crate::kernels::search::{
    AlignKernels, SearchGeometry, SearchKernels, SearchLane, SearchRules,
};
use crate::lane::state::{ctl, flag, gstate};
use crate::parity::{Scale, ToleranceFile};
use crate::reference::align::{AlignItem, AlignPost, post, token_prob};
use crate::reference::search::Arithmetic;

/// Turbo's alignment heads.
const HEADS: usize = 6;
/// Positions of the capture rows.
const POSITIONS: usize = 48;
/// The lane arena's pitch for 1,500 frames.
const PITCH: usize = 1504;

/// Every row of the alignment leg.
///
/// # Errors
///
/// A device error.
pub fn rows(runtime: &WhisperRuntime, tolerances: &ToleranceFile) -> Result<Vec<LegRow>, LegError> {
    let mut rows = vec![post_row(runtime, tolerances, AlignPost::default())?];
    let crisper = AlignPost {
        normalise: false,
        median_width: 3,
    };
    rows.push(post_row(runtime, tolerances, crisper)?);
    rows.push(token_prob_row(runtime, tolerances)?);
    Ok(rows)
}

/// Probabilities as the decoder captures them: positive, each head's row summing to about one
/// over 1,500 frames, rounded to FP16.
fn captured(items: usize) -> Vec<f32> {
    let raw = fp16_values(items * POSITIONS * HEADS * PITCH, 41, 2.0, 0.0);
    raw.chunks(PITCH)
        .flat_map(|row| {
            let e: Vec<f32> = row.iter().map(|x| x.exp()).collect();
            let sum: f32 = e[..1500].iter().sum();
            e.into_iter().enumerate().map(move |(f, v)| {
                if f < 1500 {
                    f16::from_f32(v / sum).to_f32()
                } else {
                    0.0
                }
            })
        })
        .collect()
}

fn post_row(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
    settings: AlignPost,
) -> Result<LegRow, LegError> {
    let stream = runtime.stream();
    let kernels = AlignKernels::load(runtime)?;
    let items = [
        AlignItem {
            tokens: 40,
            first: 3,
            frames: 1500,
        },
        AlignItem {
            tokens: 17,
            first: 11,
            frames: 911,
        },
        AlignItem {
            tokens: 9,
            first: 4,
            frames: 3,
        },
    ];
    let mut probs = captured(items.len());
    // Head 2 of the cropped item's token 5 attends only past its 911 frames, so every in-window
    // FP16 probability is 0 (distil-large-v3.5 on a short window): the head mean leaves it out.
    let lost = (POSITIONS * HEADS + 5 * HEADS + 2) * PITCH;
    for (f, p) in probs[lost..lost + PITCH].iter_mut().enumerate() {
        *p = if (911..1500).contains(&f) {
            1.0 / 589.0
        } else {
            0.0
        };
    }
    let (placed, out_len) = pack(&items);
    let records = stream.clone_htod(&encode_items(&placed)?)?;
    let mut align = stream.clone_htod(&super::bits(&probs))?;
    let mut out = stream.alloc_zeros::<u16>(out_len.max(1))?;
    let geo = AlignGeometry {
        items: items.len(),
        heads: HEADS,
        positions: POSITIONS,
        pitch: PITCH,
    };
    let batch = AlignBatch {
        geo,
        items: &records.as_view(),
        placed: &placed,
        post: settings,
    };
    kernels.post(
        stream,
        &mut align.as_view_mut(),
        &batch,
        &mut out.as_view_mut(),
    )?;
    let device = stream.clone_dtoh(&out)?;
    let mut want = Vec::with_capacity(out_len);
    for (a, item) in items.iter().enumerate() {
        let start = a * POSITIONS * HEADS * PITCH;
        let rows = &probs[start..start + item.tokens * HEADS * PITCH];
        want.extend(
            post(rows, (HEADS, PITCH), *item, settings, Arithmetic::F16).map_err(|e| {
                LegError::Oracle {
                    path: "walign leg".into(),
                    reason: e.to_string(),
                }
            })?,
        );
    }
    let case = format!(
        "{} items of {HEADS} heads, frames 1500, 911 (one head of one token outside them) and 3, \
         normalised {}, median width {}",
        items.len(),
        settings.normalise,
        settings.median_width
    );
    judge_f16(
        "walign_post",
        case,
        (&device[..out_len], &want),
        Scale::PerElement(&magnitudes(&want)),
        tolerances,
    )
}

fn token_prob_row(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
) -> Result<LegRow, LegError> {
    let stream: &Arc<CudaStream> = runtime.stream();
    let kernels = SearchKernels::load(runtime)?;
    let (rows, vocab, eot) = (8usize, 600usize, 400u32);
    let geo = SearchGeometry {
        groups: rows,
        width: 1,
        positions: POSITIONS,
        vocab,
        ctl_words: ctl::WORDS,
        gstate_words: gstate::WORDS,
        finished_slots: 1,
    };
    let mut image = LaneImage::new(geo);
    let logits = fp16_values(rows * vocab, 43, 6.0, 0.0);
    for r in 0..rows {
        let n = 5 + 4 * r;
        for j in 0..n {
            // Mostly text tokens; every seventh past the end token, whose probability is 0.
            let token = if j % 7 == 6 {
                450 + j
            } else {
                (r * 37 + j * 13) % 400
            };
            image.tok[r * POSITIONS + j] = i32::try_from(token).unwrap_or(0);
            image.hist[r * POSITIONS + j] = i32::try_from(r).unwrap_or(0);
        }
        image.plen[r] = i32::try_from(n).unwrap_or(0);
        image.flags[r] = flag::ACTIVE | flag::FORCED | flag::CAPTURE;
    }
    let mut dev = Device::upload(stream, &image)?;
    let logits_dev = stream.clone_htod(&logits)?;
    let mut tprob = stream.alloc_zeros::<f32>(rows * POSITIONS)?;
    let empty = stream.alloc_zeros::<u32>(1)?;
    let none = empty.slice(..0);
    let lane = SearchLane {
        geo,
        rules: SearchRules {
            suppress: &none,
            suppress_begin: &none,
            eot,
            no_speech: 401,
            no_timestamps: 402,
            no_repeat_ngram_size: 0,
            f16_scores: true,
        },
    };
    for _ in 0..POSITIONS {
        kernels.token_prob(
            stream,
            &logits_dev.as_view(),
            &mut dev.buffers(),
            &lane,
            &mut tprob.as_view_mut(),
        )?;
    }
    let got = stream.clone_dtoh(&tprob)?;
    let (mut device, mut want) = (Vec::new(), Vec::new());
    for r in 0..rows {
        let n = 5 + 4 * r;
        let row = &logits[r * vocab..(r + 1) * vocab];
        for p in 0..n - 1 {
            let next = u32::try_from(image.tok[r * POSITIONS + p + 1]).unwrap_or(0);
            device.push(f16::from_f32(got[r * POSITIONS + p]).to_bits());
            want.push(token_prob(row, next, eot, Arithmetic::F16));
        }
    }
    let case = format!("{rows} forced rows of 4 to 32 tokens, vocabulary {vocab}");
    judge_f16(
        "wsearch_token_prob",
        case,
        (&device, &want),
        Scale::PerElement(&magnitudes(&want)),
        tolerances,
    )
}
