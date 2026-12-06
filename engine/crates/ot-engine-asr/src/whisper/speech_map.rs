//! `SpeechTimestampsMap` and `restore_speech_timestamps` (`faster_whisper/vad.py:246-290`,
//! `faster_whisper/transcribe.py:1844-1870` at v1.2.1): times on the speech-only timeline the
//! batched pipeline decodes back to the file's.
//!
//! Chunks that touch (one's end is the next's start) map the same whether given apart or merged,
//! because the silence before each is the same; a window dump's merged sample ranges are
//! therefore a valid input.

use super::words::{TimedWord, np_round2};

/// Samples per second of the PCM the chunks index.
const SAMPLE_RATE: f64 = 16_000.0;

/// Speech-timeline times back to the file's.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct SpeechTimestampsMap {
    chunk_end_sample: Vec<i64>,
    total_silence_before: Vec<f64>,
}

impl SpeechTimestampsMap {
    /// The map of speech chunks `[start, end)` in samples at 16 kHz, in order.
    #[must_use]
    #[expect(
        clippy::cast_precision_loss,
        reason = "a sample count is far below 2^52"
    )]
    pub fn new(chunks: &[[u64; 2]]) -> Self {
        let (mut previous_end, mut silent) = (0i64, 0i64);
        let mut map = Self::default();
        for &[start, end] in chunks {
            let (start, end) = (sample(start), sample(end));
            silent += start - previous_end;
            previous_end = end;
            map.chunk_end_sample.push(end - silent);
            map.total_silence_before.push(silent as f64 / SAMPLE_RATE);
        }
        map
    }

    /// `get_chunk_index`.
    #[must_use]
    #[expect(
        clippy::cast_possible_truncation,
        reason = "Python's int() of a time in samples, as the original truncates"
    )]
    pub fn chunk_index(&self, time: f64, is_end: bool) -> usize {
        let sample = (time * SAMPLE_RATE) as i64;
        if is_end && let Some(i) = self.chunk_end_sample.iter().position(|&e| e == sample) {
            return i;
        }
        let bisect = self.chunk_end_sample.partition_point(|&e| e <= sample);
        bisect.min(self.chunk_end_sample.len().saturating_sub(1))
    }

    /// `get_original_time` with numpy rounding, as words carry `np.float64` times.
    #[must_use]
    pub fn original_time(&self, time: f64, chunk_index: usize) -> f64 {
        let before = self
            .total_silence_before
            .get(chunk_index)
            .copied()
            .unwrap_or(0.0);
        np_round2(before + time)
    }

    /// `restore_speech_timestamps` for one segment's words: each word maps through the chunk
    /// holding its midpoint.
    pub fn restore_words(&self, words: &mut [TimedWord]) {
        for w in words {
            let k = self.chunk_index((w.start + w.end) / 2.0, false);
            w.start = self.original_time(w.start, k);
            w.end = self.original_time(w.end, k);
        }
    }
}

fn sample(value: u64) -> i64 {
    i64::try_from(value).unwrap_or(i64::MAX)
}
