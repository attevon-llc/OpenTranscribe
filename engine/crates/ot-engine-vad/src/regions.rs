//! Speech regions from a probability stream: Silero's `get_speech_timestamps` rules.
//!
//! A port of faster-whisper 1.2.1's `get_speech_timestamps` (`faster_whisper/vad.py`, itself
//! adapted from snakers4/silero-vad, MIT) **without** the `max_speech_duration_s` split, which is
//! Whisper's window rule and lives in Whisper's planner. The oracle is faster-whisper itself:
//! `tests/fixtures/silero_v6_sample_short.json` holds its probabilities and its regions for
//! several parameter sets, recorded by `scripts/engine_fixtures/record_silero_probs.py`.
//! Thresholds are compared in f64, as Python compares a float32 probability with a float.

use std::ops::Range;

use crate::frames::{FRAME_SAMPLES, SAMPLE_RATE, VadFrames};

/// The parameters of [`regions()`]; the defaults are faster-whisper's `VadOptions`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RegionParams {
    /// A frame at or above this probability is speech.
    pub threshold: f32,
    /// Below this a frame is silence; `None` is `max(threshold - 0.15, 0.01)`.
    pub neg_threshold: Option<f32>,
    /// Regions this short or shorter are dropped, ms.
    pub min_speech_ms: u32,
    /// Silence that ends a region, ms.
    pub min_silence_ms: u32,
    /// Padding on each side of a region (halved between two close regions), ms.
    pub speech_pad_ms: u32,
}

impl Default for RegionParams {
    fn default() -> Self {
        Self {
            threshold: 0.5,
            neg_threshold: None,
            min_speech_ms: 0,
            min_silence_ms: 2000,
            speech_pad_ms: 400,
        }
    }
}

fn samples(ms: u32) -> i64 {
    i64::from(ms) * i64::from(SAMPLE_RATE) / 1000
}

/// Speech regions of `frames` as sample ranges on the original timeline, clamped to the audio
/// scanned so far. On a stream that is still growing the last region may still change: a region
/// is final once the scan is more than `min_silence_ms + speech_pad_ms` past its end.
#[must_use]
pub fn regions(frames: &VadFrames, params: &RegionParams) -> Vec<Range<u64>> {
    let threshold = f64::from(params.threshold);
    let neg = params
        .neg_threshold
        .map_or_else(|| (threshold - 0.15).max(0.01), f64::from);
    let min_speech = samples(params.min_speech_ms);
    let min_silence = samples(params.min_silence_ms);
    let pad = samples(params.speech_pad_ms);
    let audio_len = i64::try_from(frames.audio_samples()).unwrap_or(i64::MAX);
    let window = i64::try_from(FRAME_SAMPLES).unwrap_or(i64::MAX);

    let mut speeches: Vec<(i64, i64)> = Vec::new();
    let mut triggered = false;
    let mut start = 0i64;
    // 0 means "no candidate end", exactly as in the Python (a speech start is never at frame 0
    // while a candidate end is open).
    let mut temp_end = 0i64;
    let mut pos = 0i64;
    for &p in frames.probs() {
        let p = f64::from(p);
        let here = pos;
        pos = pos.saturating_add(window);
        if p >= threshold && temp_end != 0 {
            temp_end = 0;
        }
        if p >= threshold && !triggered {
            triggered = true;
            start = here;
            continue;
        }
        if p < neg && triggered {
            if temp_end == 0 {
                temp_end = here;
            }
            if here - temp_end < min_silence {
                continue;
            }
            if temp_end - start > min_speech {
                speeches.push((start, temp_end));
            }
            triggered = false;
            temp_end = 0;
        }
    }
    if triggered && audio_len - start > min_speech {
        speeches.push((start, audio_len));
    }
    pad_regions(&mut speeches, pad, audio_len);
    speeches
        .into_iter()
        .map(|(s, e)| u64::try_from(s).unwrap_or(0)..u64::try_from(e).unwrap_or(0))
        .collect()
}

/// Silero's padding pass: `pad` on each side, or half of the gap between two regions closer than
/// `2 * pad`, clamped to `[0, audio_len]`.
///
/// Half of the gap is Python's `gap // 2`, which rounds down: two regions that overlap by an odd
/// count (the callers here never produce one) come apart with a one-sample gap, where rounding
/// towards zero would leave them overlapping by one sample.
pub fn pad_regions(speeches: &mut [(i64, i64)], pad: i64, audio_len: i64) {
    let n = speeches.len();
    for i in 0..n {
        if i == 0 {
            speeches[0].0 = (speeches[0].0 - pad).max(0);
        }
        if i + 1 < n {
            let gap = speeches[i + 1].0 - speeches[i].1;
            if gap < 2 * pad {
                let half = gap.div_euclid(2);
                speeches[i].1 += half;
                speeches[i + 1].0 = (speeches[i + 1].0 - half).max(0);
            } else {
                speeches[i].1 = (speeches[i].1 + pad).min(audio_len);
                speeches[i + 1].0 = (speeches[i + 1].0 - pad).max(0);
            }
        } else {
            speeches[i].1 = (speeches[i].1 + pad).min(audio_len);
        }
    }
}
