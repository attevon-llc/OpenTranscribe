//! Whisper's windows from the VAD stream: faster-whisper 1.2.1's batched pipeline
//! (`BatchedInferencePipeline.transcribe`), the windowing v0.7.0 decodes with.
//!
//! 1. [`speech_chunks`]: `get_speech_timestamps` with `max_speech_duration_s` set to the
//!    30-second chunk length, so a speech run longer than a window is split at its last pause of
//!    more than 98 ms, or hard at the limit. The region rules without that split are
//!    `ot_engine_vad::regions`; the split is interleaved with them in the upstream loop, so the
//!    whole loop is ported here, not layered on top.
//! 2. [`collect_windows`]: `collect_chunks(max_duration = 30)`, chunks packed in order into
//!    windows of at most 30 s.
//!
//! The probabilities are numpy `float32` and the thresholds Python floats; numpy 2 compares them
//! in `float32` (NEP 50), so the thresholds are narrowed to `f32` before the comparison. Every
//! duration is a whole number of samples (16 samples per ms), so the sample arithmetic is exact
//! in integers.
//!
//! The oracle is faster-whisper itself: `tests/fixtures/whisper_windows.json`, written by
//! `scripts/engine_fixtures/record_whisper_windows.py` (`tests/whisper_plan.rs`).

use std::ops::Range;

use ot_engine_vad::{FRAME_SAMPLES, VadFrames};

use crate::backend::WindowPlanner;
use crate::options::VadOptions;
use crate::types::WindowSpec;

/// faster-whisper's `chunk_length`: the longest window, seconds.
pub const CHUNK_LENGTH_S: u32 = 30;

/// Samples per millisecond at 16 kHz.
const SAMPLES_PER_MS: i64 = 16;

/// The longest window, samples.
pub const WINDOW_SAMPLES: u64 = CHUNK_LENGTH_S as u64 * 16_000;

/// A pause this long (98 ms) is a place to split a run that reached the maximum.
const MIN_SILENCE_AT_MAX_SPEECH: i64 = 98 * SAMPLES_PER_MS;

/// The rules of [`speech_chunks`]: faster-whisper's `VadOptions` with the window's maximum.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SpeechRules {
    /// A frame at or above this probability is speech.
    pub threshold: f32,
    /// Below this a frame is silence; `None` is `max(threshold - 0.15, 0.01)`.
    pub neg_threshold: Option<f32>,
    /// Runs this short or shorter are dropped, ms.
    pub min_speech_ms: u32,
    /// Silence that ends a run, ms.
    pub min_silence_ms: u32,
    /// Padding on each side of a run, ms.
    pub speech_pad_ms: u32,
    /// The longest run, seconds.
    pub max_speech_s: u32,
}

impl SpeechRules {
    /// The rules the batched pipeline applies to a request's VAD options.
    #[must_use]
    pub fn whisper(vad: &VadOptions) -> Self {
        Self {
            threshold: vad.threshold,
            neg_threshold: None,
            min_speech_ms: vad.min_speech_ms,
            min_silence_ms: vad.min_silence_ms,
            speech_pad_ms: vad.speech_pad_ms,
            max_speech_s: CHUNK_LENGTH_S,
        }
    }

    #[expect(
        clippy::cast_possible_truncation,
        reason = "numpy compares a float32 probability with the Python float in float32 (NEP 50)"
    )]
    fn negative(&self) -> f32 {
        self.neg_threshold
            .unwrap_or_else(|| (f64::from(self.threshold) - 0.15).max(0.01) as f32)
    }
}

/// A run in progress: its start, and the bookkeeping of the max-duration split.
#[derive(Debug, Default)]
struct Scan {
    start: Option<i64>,
    temp_end: i64,
    prev_end: i64,
    next_start: i64,
    speeches: Vec<(i64, i64)>,
}

impl Scan {
    fn reset_marks(&mut self) {
        self.prev_end = 0;
        self.next_start = 0;
        self.temp_end = 0;
    }
}

/// Speech chunks of a recording of `audio_samples` samples from its frame probabilities, as
/// `get_speech_timestamps` returns them (sample ranges on the original timeline).
#[must_use]
pub fn speech_chunks(probs: &[f32], audio_samples: u64, rules: &SpeechRules) -> Vec<Range<u64>> {
    let mut chunker = Chunker::new(rules);
    for &p in probs {
        chunker.feed(p);
    }
    chunker.finish(audio_samples)
}

/// `get_speech_timestamps`' loop over the frames, one frame at a time, so a growing scan can be
/// followed: every decision at a frame depends only on that frame and the ones before it, so the
/// speeches it has pushed are final (only the run still open, the padding and the end are not).
#[derive(Debug)]
struct Chunker {
    threshold: f32,
    negative: f32,
    min_speech: i64,
    min_silence: i64,
    pad: i64,
    max_speech: i64,
    /// Frames fed so far.
    frames: usize,
    s: Scan,
}

impl Chunker {
    fn new(rules: &SpeechRules) -> Self {
        let pad = i64::from(rules.speech_pad_ms) * SAMPLES_PER_MS;
        let frame = i64::try_from(FRAME_SAMPLES).unwrap_or(i64::MAX);
        Self {
            threshold: rules.threshold,
            negative: rules.negative(),
            min_speech: i64::from(rules.min_speech_ms) * SAMPLES_PER_MS,
            min_silence: i64::from(rules.min_silence_ms) * SAMPLES_PER_MS,
            pad,
            max_speech: i64::from(rules.max_speech_s) * 1000 * SAMPLES_PER_MS - frame - 2 * pad,
            frames: 0,
            s: Scan::default(),
        }
    }

    /// The loop body for the next frame, probability `p`.
    fn feed(&mut self, p: f32) {
        let frame = i64::try_from(FRAME_SAMPLES).unwrap_or(i64::MAX);
        let pos = i64::try_from(self.frames)
            .unwrap_or(i64::MAX)
            .saturating_mul(frame);
        self.frames += 1;
        let s = &mut self.s;
        if p >= self.threshold && s.temp_end != 0 {
            s.temp_end = 0;
            if s.next_start < s.prev_end {
                s.next_start = pos;
            }
        }
        let Some(start) = s.start else {
            if p >= self.threshold {
                s.start = Some(pos);
            }
            return;
        };
        if pos - start > self.max_speech {
            if s.prev_end != 0 {
                s.speeches.push((start, s.prev_end));
                s.start = (s.next_start >= s.prev_end).then_some(s.next_start);
                s.reset_marks();
                if s.start.is_none() {
                    return;
                }
            } else {
                s.speeches.push((start, pos));
                s.start = None;
                s.reset_marks();
                return;
            }
        }
        let Some(start) = s.start else { return };
        if p < self.negative {
            if s.temp_end == 0 {
                s.temp_end = pos;
            }
            if pos - s.temp_end > MIN_SILENCE_AT_MAX_SPEECH {
                s.prev_end = s.temp_end;
            }
            if pos - s.temp_end < self.min_silence {
                return;
            }
            if s.temp_end - start > self.min_speech {
                s.speeches.push((start, s.temp_end));
            }
            s.start = None;
            s.reset_marks();
        }
    }

    /// The padded chunks that no later frame can change: the padding of a speech reads the speech
    /// before it and the start of the one after it (`pad_chunks`), so every pushed speech but the
    /// last is final. `audio_samples` (the recording so far) only clamps the last one, which is
    /// left out.
    fn settled(&self, audio_samples: u64) -> Vec<Range<u64>> {
        let n = self.s.speeches.len();
        if n < 2 {
            return Vec::new();
        }
        let mut speeches = self.s.speeches.clone();
        pad_chunks(
            &mut speeches,
            self.pad,
            i64::try_from(audio_samples).unwrap_or(i64::MAX),
        );
        ranges(&speeches[..n - 1])
    }

    /// Every chunk, once the recording of `audio_samples` samples has been fed whole.
    fn finish(mut self, audio_samples: u64) -> Vec<Range<u64>> {
        let audio_len = i64::try_from(audio_samples).unwrap_or(i64::MAX);
        if let Some(start) = self.s.start
            && audio_len - start > self.min_speech
        {
            self.s.speeches.push((start, audio_len));
        }
        pad_chunks(&mut self.s.speeches, self.pad, audio_len);
        ranges(&self.s.speeches)
    }
}

fn ranges(speeches: &[(i64, i64)]) -> Vec<Range<u64>> {
    speeches
        .iter()
        .map(|&(a, b)| u64::try_from(a).unwrap_or(0)..u64::try_from(b).unwrap_or(0))
        .collect()
}

/// Silero's padding pass: `pad` on each side, or half of the gap between two chunks closer than
/// `2 * pad`, clamped to `[0, audio_len]`.
fn pad_chunks(speeches: &mut [(i64, i64)], pad: i64, audio_len: i64) {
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

/// `collect_chunks(max_duration = 30)`: chunks packed in order into windows of at most 30 s,
/// numbered from 0. A window's spans are its chunks with touching ones joined (the same audio).
/// No speech gives no window (faster-whisper decodes nothing then).
#[must_use]
pub fn collect_windows(chunks: &[Range<u64>]) -> Vec<WindowSpec> {
    let mut windows: Vec<Vec<Range<u64>>> = Vec::new();
    let mut current: Vec<Range<u64>> = Vec::new();
    let mut duration = 0u64;
    for chunk in chunks {
        let len = chunk.end.saturating_sub(chunk.start);
        if duration + len > WINDOW_SAMPLES {
            windows.push(std::mem::take(&mut current));
            duration = 0;
        }
        match current.last_mut() {
            Some(last) if last.end == chunk.start => last.end = chunk.end,
            _ => current.push(chunk.clone()),
        }
        duration += len;
    }
    windows.push(current);
    windows
        .into_iter()
        .filter(|spans| !spans.is_empty())
        .enumerate()
        .map(|(i, spans)| WindowSpec {
            index: u32::try_from(i).unwrap_or(u32::MAX),
            spans,
        })
        .collect()
}

/// Each window's place on the speech timeline (the concatenated speech faster-whisper decodes):
/// `(offset, duration)` in seconds, `collect_chunks`' `chunk_metadata`.
#[must_use]
pub fn speech_offsets(windows: &[WindowSpec]) -> Vec<(f64, f64)> {
    let mut total = 0u64;
    windows
        .iter()
        .map(|w| {
            let samples = w.samples();
            let out = speech_place(total, samples);
            total += samples;
            out
        })
        .collect()
}

/// The `(offset, duration)` in seconds of a window of `samples` samples after `before` samples
/// of speech: one division each, so a job that places its windows as they come (the native
/// backend's open job) gets the bits [`speech_offsets`] gives.
#[must_use]
#[expect(
    clippy::cast_precision_loss,
    reason = "sample counts of one recording are far below 2^52"
)]
pub fn speech_place(before: u64, samples: u64) -> (f64, f64) {
    (before as f64 / 16_000.0, samples as f64 / 16_000.0)
}

/// The batched pipeline's planner, following the scan as it grows. A window's composition depends
/// on every chunk before it and closes only when the next chunk does not fit it, and a chunk is
/// final once the speech after it has begun ([`Chunker::settled`]), so each push hands out the
/// windows before the last one that is still open: the same windows, in the same order and
/// numbering, as planning the whole recording at once (`tests/whisper_plan.rs` checks every
/// block size against the whole plan). Recognition can start on them while the scan runs.
#[derive(Debug)]
pub struct WhisperPlanner {
    rules: SpeechRules,
    chunker: Chunker,
    /// The recording's length so far, samples.
    audio_samples: u64,
    /// Windows already handed out.
    emitted: usize,
    done: bool,
}

impl WhisperPlanner {
    /// A planner applying `rules`.
    #[must_use]
    pub fn new(rules: SpeechRules) -> Self {
        Self {
            chunker: Chunker::new(&rules),
            rules,
            audio_samples: 0,
            emitted: 0,
            done: false,
        }
    }

    /// Feeds the frames of `vad` not fed yet.
    fn follow(&mut self, vad: &VadFrames) {
        for &p in vad.probs().get(self.chunker.frames..).unwrap_or_default() {
            self.chunker.feed(p);
        }
        self.audio_samples = vad.audio_samples();
    }

    /// The windows of `windows` not handed out yet, `keep_last` holding back the open one.
    fn hand_out(&mut self, mut windows: Vec<WindowSpec>, keep_last: bool) -> Vec<WindowSpec> {
        if keep_last {
            windows.pop();
        }
        let fresh = windows.split_off(self.emitted.min(windows.len()));
        self.emitted += fresh.len();
        fresh
    }

    fn plan(&mut self) -> Vec<WindowSpec> {
        self.done = true;
        let chunker = std::mem::replace(&mut self.chunker, Chunker::new(&self.rules));
        let windows = collect_windows(&chunker.finish(self.audio_samples));
        self.hand_out(windows, false)
    }
}

impl WindowPlanner for WhisperPlanner {
    fn push(&mut self, vad: &VadFrames, _pcm_len: u64) -> Vec<WindowSpec> {
        if self.done {
            return Vec::new();
        }
        self.follow(vad);
        if vad.is_complete() {
            return self.plan();
        }
        let settled = collect_windows(&self.chunker.settled(self.audio_samples));
        self.hand_out(settled, true)
    }

    fn finish(&mut self, _pcm_len: u64) -> Vec<WindowSpec> {
        if self.done {
            return Vec::new();
        }
        self.plan()
    }
}
