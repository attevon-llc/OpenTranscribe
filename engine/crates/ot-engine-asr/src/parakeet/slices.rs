//! The slice planner (`slices.rs`): a recording becomes contiguous
//! slices of a few minutes, each read into host memory on its own.
//!
//! scriptrs takes a whole request as one host `f32` buffer and serves requests oldest first, so
//! a four-hour file submitted whole would hold 1.09 GB of host memory and starve every short
//! file behind it. A slice is the unit of host memory, of fairness and of progress.
//!
//! - **Where a slice ends.** The longest pause of at least `min_cut_silence_ms` that lies
//!   between `slice_min_s` and `slice_max_s` after the slice's start, cut in the middle of it,
//!   so no word is split and no merge across slices is needed. The ties go to the pause nearest
//!   `slice_target_s`. With no such pause the slice is cut hard at `slice_max_s`, at the frame
//!   of the last 5 s that the VAD rates least likely to be speech, and the cut is counted
//!   (`SlicePlanner::hard_seams`).
//! - **Silence is not submitted.** With the VAD on, a pause longer than `skip_silence_s` ends
//!   its slice (half a second past the last speech) and the next slice starts half a second
//!   before the next speech. The VAD never makes short windows: upstream measured that hurting
//!   far-field Parakeet ([CR section 5.6]).
//! - **Pure and incremental.** The planner reads only the VAD frames and never the audio, so a
//!   slice leaves as soon as the scan has passed the end of its search range.

#[cfg(any(test, feature = "parakeet-backend"))]
use std::ops::Range;
#[cfg(any(test, feature = "parakeet-backend"))]
use std::sync::Arc;
#[cfg(any(test, feature = "parakeet-backend"))]
use std::sync::atomic::{AtomicU64, Ordering};

#[cfg(any(test, feature = "parakeet-backend"))]
use ot_engine_vad::{FRAME_SAMPLES, RegionParams, VadFrames, regions};

#[cfg(any(test, feature = "parakeet-backend"))]
use crate::backend::WindowPlanner;
use crate::options::VadOptions;
#[cfg(any(test, feature = "parakeet-backend"))]
use crate::types::WindowSpec;

/// Samples per second at 16 kHz.
#[cfg(any(test, feature = "parakeet-backend"))]
const RATE: u64 = 16_000;

/// How far before a hard cut the quietest frame is looked for, seconds.
#[cfg(any(test, feature = "parakeet-backend"))]
const HARD_CUT_LOOKBACK_S: u64 = 5;

/// Silence kept on each side of a skipped pause, ms: the model gets a little context.
#[cfg(any(test, feature = "parakeet-backend"))]
const SKIP_MARGIN_MS: u64 = 500;

#[cfg(test)]
#[cfg(any(test, feature = "parakeet-backend"))]
pub(crate) const F32_BYTES: u64 = 4;

/// The planner's rules.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SliceRules {
    /// The slice length the cut prefers, seconds.
    pub target_s: u32,
    /// The earliest a cut may fall after the slice's start, seconds.
    pub min_s: u32,
    /// The longest a slice may be, seconds.
    pub max_s: u32,
    /// The shortest pause a cut may fall in, ms.
    pub min_cut_silence_ms: u32,
    /// Pauses longer than this are not submitted, seconds; `None` submits everything (VAD off).
    pub skip_silence_s: Option<u32>,
    /// Speech probability at or above which a frame is speech.
    pub threshold: f32,
}

impl SliceRules {
    /// The rules for a request: `vad.enabled` keeps the profile's skipping (off otherwise) and
    /// `vad.threshold` rates the frames.
    #[cfg(any(test, feature = "parakeet-backend"))]
    #[must_use]
    pub(crate) fn for_request(self, vad: &VadOptions) -> Self {
        Self {
            skip_silence_s: self.skip_silence_s.filter(|_| vad.enabled),
            threshold: vad.threshold,
            ..self
        }
    }

    /// The rules as the profile sets them, before a request.
    #[must_use]
    pub fn from_profile(
        target_s: u32,
        min_s: u32,
        max_s: u32,
        min_cut_silence_ms: u32,
        skip_silence_s: u32,
    ) -> Self {
        Self {
            target_s,
            min_s,
            max_s,
            min_cut_silence_ms,
            skip_silence_s: Some(skip_silence_s),
            threshold: VadOptions::default().threshold,
        }
    }

    /// The most host memory one slice may take as `f32`, bytes.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn max_slice_bytes(&self) -> u64 {
        u64::from(self.max_s) * RATE * F32_BYTES
    }

    #[cfg(any(test, feature = "parakeet-backend"))]
    fn pause_params(&self) -> RegionParams {
        RegionParams {
            threshold: self.threshold,
            neg_threshold: None,
            min_speech_ms: 0,
            min_silence_ms: self.min_cut_silence_ms,
            speech_pad_ms: 0,
        }
    }
}

/// The frames the planner still needs: those from `first_frame` on.
#[cfg(any(test, feature = "parakeet-backend"))]
#[derive(Debug, Default)]
struct Tail {
    first_frame: usize,
    probs: Vec<f32>,
    /// Audio scanned so far, samples from the recording's start.
    audio_samples: u64,
    complete: bool,
}

#[cfg(any(test, feature = "parakeet-backend"))]
impl Tail {
    #[cfg(any(test, feature = "parakeet-backend"))]
    fn keep(&mut self, vad: &VadFrames, from_sample: u64) {
        self.first_frame = usize::try_from(from_sample / FRAME_SAMPLES).unwrap_or(usize::MAX);
        self.probs = vad
            .probs()
            .get(self.first_frame..)
            .unwrap_or_default()
            .to_vec();
        self.audio_samples = vad.audio_samples();
        self.complete = vad.is_complete();
    }

    /// Forgets the frames before `sample`.
    #[cfg(any(test, feature = "parakeet-backend"))]
    fn keep_from(&mut self, sample: u64) {
        let first = usize::try_from(sample / FRAME_SAMPLES).unwrap_or(usize::MAX);
        if first > self.first_frame {
            let drop = (first - self.first_frame).min(self.probs.len());
            self.probs.drain(..drop);
            self.first_frame += drop;
        }
    }

    #[cfg(any(test, feature = "parakeet-backend"))]
    fn base(&self) -> u64 {
        self.first_frame as u64 * FRAME_SAMPLES
    }

    /// Speech runs of the tail on the recording's timeline, split by pauses of the rules' length.
    #[cfg(any(test, feature = "parakeet-backend"))]
    fn speech(&self, rules: &SliceRules) -> Vec<Range<u64>> {
        let frames = VadFrames::from_parts(
            self.probs.clone(),
            self.audio_samples.saturating_sub(self.base()),
            self.complete,
        );
        let base = self.base();
        regions(&frames, &rules.pause_params())
            .into_iter()
            .map(|r| r.start + base..r.end + base)
            .collect()
    }

    /// The frame start in `lo..hi` the VAD rates least likely speech (the latest on a tie).
    #[cfg(any(test, feature = "parakeet-backend"))]
    fn quietest(&self, lo: u64, hi: u64) -> Option<u64> {
        let base = self.base();
        let first = usize::try_from(lo.saturating_sub(base).div_ceil(FRAME_SAMPLES)).ok()?;
        let last = usize::try_from(hi.saturating_sub(base) / FRAME_SAMPLES).ok()?;
        let (mut best, mut best_p) = (None, f32::INFINITY);
        for i in first..last.min(self.probs.len()) {
            let p = self.probs[i];
            if p <= best_p {
                best = Some(base + i as u64 * FRAME_SAMPLES);
                best_p = p;
            }
        }
        best
    }
}

/// Plans the slices of one job (module docs).
#[cfg(any(test, feature = "parakeet-backend"))]
#[derive(Debug)]
pub(crate) struct SlicePlanner {
    rules: SliceRules,
    cursor: u64,
    next_index: u32,
    tail: Tail,
    seams: Arc<AtomicU64>,
    finished: bool,
}

#[cfg(any(test, feature = "parakeet-backend"))]
impl SlicePlanner {
    /// A planner applying `rules`; hard cuts are counted in `seams`.
    #[cfg(any(test, feature = "parakeet-backend"))]
    #[must_use]
    pub(crate) fn new(rules: SliceRules, seams: Arc<AtomicU64>) -> Self {
        Self {
            rules,
            cursor: 0,
            next_index: 0,
            tail: Tail::default(),
            seams,
            finished: false,
        }
    }

    #[cfg(any(test, feature = "parakeet-backend"))]
    fn emit(&mut self, start: u64, end: u64, out: &mut Vec<WindowSpec>) {
        if end > start {
            out.push(WindowSpec {
                index: self.next_index,
                spans: std::iter::once(start..end).collect(),
            });
            self.next_index += 1;
        }
    }

    /// Cuts every slice that is final with the frames seen.
    #[cfg(any(test, feature = "parakeet-backend"))]
    fn plan(&mut self, complete: bool) -> Vec<WindowSpec> {
        let mut out = Vec::new();
        let r = self.rules;
        let known = self.tail.audio_samples;
        let (max, min) = (u64::from(r.max_s) * RATE, u64::from(r.min_s) * RATE);
        let margin = SKIP_MARGIN_MS * RATE / 1000;
        while !self.finished {
            let speech = self.tail.speech(&r);
            let speech: Vec<Range<u64>> =
                speech.into_iter().filter(|s| s.end > self.cursor).collect();
            if let Some(skip) = r.skip_silence_s.map(|s| u64::from(s) * RATE) {
                // Leading silence: before the first speech, or all of it when there is none.
                let lead_end = speech
                    .first()
                    .map_or(if complete { known } else { 0 }, |s| s.start);
                if lead_end.saturating_sub(self.cursor) > skip {
                    self.cursor = lead_end.saturating_sub(margin).max(self.cursor);
                } else if speech.is_empty() && !complete && known.saturating_sub(self.cursor) > skip
                {
                    self.cursor = known.saturating_sub(margin).max(self.cursor);
                }
            }
            if speech.is_empty() && r.skip_silence_s.is_some() {
                if complete {
                    self.cursor = known;
                    self.finished = true;
                }
                break;
            }
            let remaining = known.saturating_sub(self.cursor);
            if remaining == 0 {
                self.finished = complete;
                break;
            }
            if let Some((end, next)) = self.skipped_pause(&speech, margin) {
                let start = self.cursor;
                self.emit(start, end, &mut out);
                self.cursor = next;
                self.tail.keep_from(next);
                continue;
            }
            if complete && remaining <= max {
                let start = self.cursor;
                let end = self.trailing_end(&speech, margin, known);
                self.emit(start, end, &mut out);
                self.cursor = known;
                self.finished = true;
                break;
            }
            if !complete && known < self.cursor + max {
                break;
            }
            let (start, end) = (self.cursor, self.cut(&speech, min, max));
            self.emit(start, end, &mut out);
            self.cursor = end;
            self.tail.keep_from(end);
        }
        out
    }

    /// With skipping on, the first pause longer than the skip length inside the next slice's
    /// reach, as (end of this slice, start of the next).
    #[cfg(any(test, feature = "parakeet-backend"))]
    fn skipped_pause(&self, speech: &[Range<u64>], margin: u64) -> Option<(u64, u64)> {
        let skip = u64::from(self.rules.skip_silence_s?) * RATE;
        let reach = self.cursor + u64::from(self.rules.max_s) * RATE;
        speech.windows(2).find_map(|w| {
            let (gap_start, gap_end) = (w[0].end, w[1].start);
            (gap_end - gap_start > skip && gap_start + margin > self.cursor && gap_start < reach)
                .then_some((gap_start + margin, gap_end.saturating_sub(margin)))
        })
    }

    /// Where the last slice ends: the recording's end, or half a second past the last speech
    /// when the silence after it is to be skipped.
    #[cfg(any(test, feature = "parakeet-backend"))]
    fn trailing_end(&self, speech: &[Range<u64>], margin: u64, known: u64) -> u64 {
        match (self.rules.skip_silence_s, speech.last()) {
            (Some(skip), Some(last)) if known.saturating_sub(last.end) > u64::from(skip) * RATE => {
                (last.end + margin).min(known)
            }
            _ => known,
        }
    }

    /// The end of the slice that starts at the cursor and cannot reach the recording's end.
    #[cfg(any(test, feature = "parakeet-backend"))]
    fn cut(&mut self, speech: &[Range<u64>], min: u64, max: u64) -> u64 {
        let (lo, hi) = (self.cursor + min, self.cursor + max);
        let target = self.cursor + u64::from(self.rules.target_s) * RATE;
        let need = u64::from(self.rules.min_cut_silence_ms) * RATE / 1000;
        let mut gaps: Vec<Range<u64>> = Vec::new();
        let mut at = self.cursor;
        for s in speech {
            gaps.push(at..s.start.max(at));
            at = s.end.max(at);
        }
        gaps.push(at..self.tail.audio_samples);
        let best = gaps
            .into_iter()
            .map(|g| g.start.max(lo)..g.end.min(hi))
            .filter(|g| g.end > g.start && g.end - g.start >= need)
            .min_by_key(|g| {
                let mid = g.start + (g.end - g.start) / 2;
                (std::cmp::Reverse(g.end - g.start), mid.abs_diff(target))
            });
        if let Some(g) = best {
            return g.start + (g.end - g.start) / 2;
        }
        self.seams.fetch_add(1, Ordering::Relaxed);
        let from = hi.saturating_sub(HARD_CUT_LOOKBACK_S * RATE).max(lo);
        self.tail.quietest(from, hi).unwrap_or(hi).clamp(lo, hi)
    }
}

#[cfg(any(test, feature = "parakeet-backend"))]
impl WindowPlanner for SlicePlanner {
    fn push(&mut self, vad: &VadFrames, _pcm_len: u64) -> Vec<WindowSpec> {
        self.tail.keep(vad, self.cursor);
        self.plan(vad.is_complete())
    }

    fn finish(&mut self, pcm_len: u64) -> Vec<WindowSpec> {
        self.tail.complete = true;
        self.tail.audio_samples = self.tail.audio_samples.max(pcm_len);
        self.plan(true)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Frames for `runs` of (seconds, speech): speech is probability 0.95, silence 0.02.
    fn frames(runs: &[(f64, bool)], complete: bool) -> VadFrames {
        let mut probs = Vec::new();
        for &(secs, speech) in runs {
            #[expect(
                clippy::cast_possible_truncation,
                clippy::cast_sign_loss,
                reason = "test sizes"
            )]
            let n = (secs * RATE as f64 / FRAME_SAMPLES as f64).round() as usize;
            probs.extend(std::iter::repeat_n(if speech { 0.95 } else { 0.02 }, n));
        }
        let audio = probs.len() as u64 * FRAME_SAMPLES;
        VadFrames::from_parts(probs, audio, complete)
    }

    fn rules() -> SliceRules {
        SliceRules::from_profile(300, 240, 600, 300, 10)
    }

    fn plan_all(runs: &[(f64, bool)], rules: SliceRules) -> (Vec<WindowSpec>, u64) {
        let seams = Arc::new(AtomicU64::new(0));
        let mut p = SlicePlanner::new(rules, Arc::clone(&seams));
        let v = frames(runs, true);
        let mut out = p.push(&v, v.audio_samples());
        out.extend(p.finish(v.audio_samples()));
        (out, seams.load(Ordering::Relaxed))
    }

    fn secs(r: &Range<u64>) -> (f64, f64) {
        (r.start as f64 / 16_000.0, r.end as f64 / 16_000.0)
    }

    #[test]
    fn slice_cut_lands_in_longest_silence() {
        // Pauses of 1 s at 300 s and 2 s at 450 s; the cut must take the longer one.
        let runs = [
            (300.0, true),
            (1.0, false),
            (149.0, true),
            (2.0, false),
            (248.0, true),
        ];
        let (slices, seams) = plan_all(&runs, rules());
        assert_eq!(slices.len(), 2);
        let (_, end) = secs(&slices[0].spans[0]);
        assert!((end - 451.0).abs() < 0.1, "cut at {end}");
        assert_eq!(slices[1].spans[0].start, slices[0].spans[0].end);
        assert_eq!(seams, 0);
    }

    #[test]
    fn hard_seam_when_no_silence_increments_metric() {
        let (slices, seams) = plan_all(&[(1000.0, true)], rules());
        assert_eq!(seams, 1);
        let (_, end) = secs(&slices[0].spans[0]);
        assert!((595.0..=600.0).contains(&end), "hard cut at {end}");
        assert_eq!(slices.len(), 2);
    }

    #[test]
    fn hard_cut_prefers_the_quietest_frame_of_the_last_five_seconds() {
        let mut v = frames(&[(1000.0, true)], true);
        let mut probs = v.probs().to_vec();
        let quiet = (597.0 * 16_000.0 / 512.0) as usize;
        probs[quiet] = 0.3;
        v = VadFrames::from_parts(probs, v.audio_samples(), true);
        let mut p = SlicePlanner::new(rules(), Arc::default());
        let mut out = p.push(&v, v.audio_samples());
        out.extend(p.finish(v.audio_samples()));
        assert_eq!(out[0].spans[0].end, quiet as u64 * FRAME_SAMPLES);
    }

    #[test]
    fn long_silence_is_not_submitted() {
        let runs = [(100.0, true), (60.0, false), (40.0, true)];
        let (slices, _) = plan_all(&runs, rules());
        assert_eq!(slices.len(), 2);
        let (a0, a1) = secs(&slices[0].spans[0]);
        let (b0, b1) = secs(&slices[1].spans[0]);
        assert!((a0, a1) == (0.0, a1) && (a1 - 100.5).abs() < 0.1, "{a1}");
        assert!(
            (b0 - 159.5).abs() < 0.1 && (b1 - 200.0).abs() < 0.1,
            "{b0}..{b1}"
        );
    }

    #[test]
    fn silence_is_submitted_when_the_vad_is_off() {
        let runs = [(100.0, true), (60.0, false), (40.0, true)];
        let off = rules().for_request(&VadOptions {
            enabled: false,
            ..VadOptions::default()
        });
        let (slices, _) = plan_all(&runs, off);
        assert_eq!(slices.len(), 1);
        assert_eq!(secs(&slices[0].spans[0]), (0.0, 200.0));
    }

    #[test]
    fn a_recording_with_no_speech_makes_no_slice() {
        let (slices, _) = plan_all(&[(120.0, false)], rules());
        assert!(slices.is_empty());
    }

    #[test]
    fn slice_never_exceeds_slice_max_and_slices_tile_the_speech() {
        let patterns: [&[(f64, bool)]; 3] = [
            &[
                (700.0, true),
                (0.5, false),
                (700.0, true),
                (0.2, false),
                (900.0, true),
            ],
            &[(1300.0, true), (3.0, false), (50.0, true)],
            &[
                (240.0, true),
                (0.4, false),
                (600.0, true),
                (0.4, false),
                (30.0, true),
            ],
        ];
        for runs in patterns {
            let (slices, _) = plan_all(runs, rules());
            let total: f64 = runs.iter().map(|r| r.0).sum();
            let mut prev_end = 0;
            for s in &slices {
                let r = &s.spans[0];
                assert!(r.end - r.start <= 600 * 16_000, "slice over max: {s:?}");
                assert!(r.start >= prev_end, "slices overlap");
                prev_end = r.end;
            }
            assert!(secs(&slices.last().unwrap().spans[0]).1 >= total - 1.0);
        }
    }

    #[test]
    fn host_pcm_of_a_slice_is_bounded_whatever_the_recording_length() {
        // Four hours of continuous speech: no slice may need more than slice_max_s of f32.
        let (slices, _) = plan_all(&[(4.0 * 3600.0, true)], rules());
        assert!(slices.len() > 20);
        let worst = slices
            .iter()
            .map(|s| s.samples() * F32_BYTES)
            .max()
            .unwrap();
        assert!(worst <= rules().max_slice_bytes());
        assert_eq!(rules().max_slice_bytes(), 38_400_000);
    }

    #[test]
    fn slices_leave_as_the_scan_passes_their_search_range() {
        let seams = Arc::new(AtomicU64::new(0));
        let mut p = SlicePlanner::new(rules(), seams);
        let part = frames(&[(500.0, true)], false);
        assert!(
            p.push(&part, part.audio_samples()).is_empty(),
            "range not scanned yet"
        );
        let more = frames(&[(500.0, true), (2.0, false), (100.0, true)], false);
        let out = p.push(&more, more.audio_samples());
        assert_eq!(out.len(), 1);
        assert!((secs(&out[0].spans[0]).1 - 501.0).abs() < 0.1);
    }
}
