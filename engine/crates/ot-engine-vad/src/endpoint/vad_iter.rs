//! [`VadIterator`]: Silero's `VADIterator` over a probability stream.
//!
//! A port of `VADIterator` from `snakers4/silero-vad` (`src/silero_vad/utils_vad.py`, commit
//! `446da2ad95fc90d67a3b12e12ea3f5410b9b3ec4`, MIT), which turns one speech probability per
//! 512-sample window into speech start and end events. The reference calls its model per window;
//! the engine already has the probability of every window ([`crate::VadFrames`]), so
//! [`VadIterator::push`] takes the probability and keeps everything else of the reference's
//! `__call__`: the arithmetic, the order of its checks, and its two thresholds.
//!
//! Parity: `tests/endpoint_vad_iter.rs` replays the reference on scripted and seeded
//! probabilities (`scripts/bench/live_goldens/gen_vad_iter.py`, `tests/fixtures/live/vad_iter.json`)
//! and compares every event sample exactly. Probabilities are compared in `f64`, as Python
//! compares a float32 probability with a float.
//!
//! # Deviations
//!
//! None. The timing arithmetic is integral in the reference too (`16 * ms` samples at 16 kHz),
//! so it is done in integers here.

use crate::frames::{FRAME_SAMPLES, SAMPLE_RATE};

/// The parameters of the reference's constructor (16 kHz only); the defaults are Silero's.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct VadIterParams {
    /// Probabilities at or above this start speech.
    pub threshold: f64,
    /// While in speech, probabilities below this count as silence; `None` is
    /// `max(threshold - 0.15, 0.01)`.
    pub neg_threshold: Option<f64>,
    /// Silence that ends speech, ms.
    pub min_silence_ms: u32,
    /// Padding put before a start and after an end, ms.
    pub speech_pad_ms: u32,
}

impl Default for VadIterParams {
    fn default() -> Self {
        Self {
            threshold: 0.5,
            neg_threshold: None,
            min_silence_ms: 100,
            speech_pad_ms: 30,
        }
    }
}

/// What a window changed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum VadEvent {
    /// Speech started at this sample (padded back, never before the previous end).
    Start(u64),
    /// Speech ended at this sample (padded forward).
    End(u64),
}

/// The state of Silero's `VADIterator`.
#[derive(Debug, Clone)]
pub struct VadIterator {
    threshold: f64,
    neg_threshold: f64,
    min_silence: i64,
    pad: i64,
    window: i64,
    triggered: bool,
    /// Where the current silence began; 0 is "none", as in the reference (a real value is at least
    /// one window, so 0 is never ambiguous).
    temp_end: i64,
    current_sample: i64,
    last_speech_end: i64,
    /// Where the last finished silence began, for [`Self::trailing_silence_samples`].
    silence_from: i64,
}

impl VadIterator {
    /// Starts an iterator at sample 0.
    #[must_use]
    pub fn new(params: &VadIterParams) -> Self {
        let per_ms = i64::from(SAMPLE_RATE) / 1000;
        Self {
            threshold: params.threshold,
            neg_threshold: params
                .neg_threshold
                .unwrap_or_else(|| (params.threshold - 0.15).max(0.01)),
            min_silence: per_ms * i64::from(params.min_silence_ms),
            pad: per_ms * i64::from(params.speech_pad_ms),
            window: i64::try_from(FRAME_SAMPLES).unwrap_or(512),
            triggered: false,
            temp_end: 0,
            current_sample: 0,
            last_speech_end: 0,
            silence_from: 0,
        }
    }

    /// Back to sample 0 with no speech, as the reference's `reset_states`.
    pub fn reset(&mut self) {
        self.triggered = false;
        self.temp_end = 0;
        self.current_sample = 0;
        self.last_speech_end = 0;
        self.silence_from = 0;
    }

    /// Feeds the probability of the next 512-sample window; returns the event it caused, if any.
    pub fn push(&mut self, probability: f32) -> Option<VadEvent> {
        self.current_sample += self.window;
        let p = f64::from(probability);
        if p >= self.threshold && self.temp_end != 0 {
            self.temp_end = 0;
        }
        if p >= self.threshold && !self.triggered {
            self.triggered = true;
            // The left pad must not reach back into the previous segment.
            let start = self
                .last_speech_end
                .max(self.current_sample - self.pad - self.window);
            return Some(VadEvent::Start(as_sample(start)));
        }
        if p < self.neg_threshold && self.triggered {
            if self.temp_end == 0 {
                self.temp_end = self.current_sample;
            }
            if self.current_sample - self.temp_end < self.min_silence {
                return None;
            }
            let end = self.temp_end + self.pad - self.window;
            self.silence_from = self.temp_end;
            self.temp_end = 0;
            self.triggered = false;
            self.last_speech_end = end;
            return Some(VadEvent::End(as_sample(end)));
        }
        None
    }

    /// Samples consumed so far.
    #[must_use]
    pub fn current_sample(&self) -> u64 {
        as_sample(self.current_sample)
    }

    /// Whether the iterator is inside speech (a start was reported and no end yet).
    #[must_use]
    pub fn in_speech(&self) -> bool {
        self.triggered
    }

    /// Samples of silence at the end of the stream so far, by the iterator's own measure: in
    /// speech, the time since the first window below the negative threshold (0 if there is none);
    /// outside speech, the time since the last silence began (since sample 0 if there was no
    /// speech yet).
    #[must_use]
    pub fn trailing_silence_samples(&self) -> u64 {
        let since = if self.triggered {
            if self.temp_end == 0 {
                self.current_sample
            } else {
                self.temp_end
            }
        } else {
            self.silence_from
        };
        as_sample(self.current_sample - since)
    }
}

fn as_sample(value: i64) -> u64 {
    u64::try_from(value).unwrap_or(0)
}
