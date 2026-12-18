//! The quality rules faster-whisper judges a decoded window by (`transcribe.py:1402-1530`,
//! `1213-1236`): compression ratio, average log probability and no-speech probability.
//!
//! Numbers are `f64`, as Python holds them. The compression ratio is the UTF-8 length over the
//! length of `zlib.compress` at its default level 6 (`transcribe.py:1879-1881`); flate2 runs
//! zlib's own deflate (bundled, static), because the Rust deflaters (miniz_oxide, zlib-rs) give
//! other lengths for the same input, which moves a ratio across the 2.4 threshold.

use std::io::Write;

use flate2::Compression;
use flate2::write::ZlibEncoder;

use super::options::FallbackOptions;

/// What one decoding attempt of a window looked like.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Quality {
    /// faster-whisper's average log probability ([`super::avg_logprob`]).
    pub avg_logprob: f64,
    /// [`compression_ratio`] of the stripped text.
    pub compression_ratio: f64,
    /// Probability of `<|nospeech|>` at the start of the transcript.
    pub no_speech_prob: f64,
}

impl Quality {
    /// The quality of an attempt from its best hypothesis.
    ///
    /// `text` is the tokenizer's decoding of the hypothesis' tokens (faster-whisper's
    /// `tokenizer.decode`, which drops ids at or above `<|endoftext|>`); it is stripped as Python's
    /// `str.strip()` strips before the ratio is taken (`transcribe.py:1468-1469`).
    #[must_use]
    pub fn of_attempt(avg_logprob: f64, text: &str, no_speech_prob: f32) -> Self {
        Self {
            avg_logprob,
            compression_ratio: compression_ratio(py_strip(text)),
            no_speech_prob: f64::from(no_speech_prob),
        }
    }

    /// Whether faster-whisper would decode the window again at the next temperature
    /// (`transcribe.py:1478-1515`).
    #[must_use]
    pub(crate) fn needs_fallback(&self, rules: &FallbackOptions) -> bool {
        let too_repetitive = rules
            .compression_ratio_threshold
            .is_some_and(|t| self.compression_ratio > t);
        let too_unlikely = rules
            .log_prob_threshold
            .is_some_and(|t| self.avg_logprob < t);
        (too_repetitive || too_unlikely) && !self.is_silence_on_fallback(rules)
    }

    /// The fallback's "silence" exception: no fallback when the no-speech probability is high
    /// AND the log probability is low (`transcribe.py:1507-1513`).
    fn is_silence_on_fallback(&self, rules: &FallbackOptions) -> bool {
        rules
            .no_speech_threshold
            .is_some_and(|t| self.no_speech_prob > t)
            && rules
                .log_prob_threshold
                .is_some_and(|t| self.avg_logprob < t)
    }

    /// Whether the window's result is dropped as silence (`generate_segments`,
    /// `transcribe.py:1213-1236`): a no-speech probability above the threshold, unless the
    /// average log probability is above the log-probability threshold.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn skip_as_silence(&self, rules: &FallbackOptions) -> bool {
        let Some(threshold) = rules.no_speech_threshold else {
            return false;
        };
        self.no_speech_prob > threshold
            && !rules
                .log_prob_threshold
                .is_some_and(|t| self.avg_logprob > t)
    }
}

/// `len(text.encode("utf-8")) / len(zlib.compress(text.encode("utf-8")))`.
#[must_use]
pub fn compression_ratio(text: &str) -> f64 {
    let bytes = text.as_bytes();
    let mut encoder = ZlibEncoder::new(Vec::new(), Compression::new(6));
    // Writing to a Vec cannot fail; an error would leave the stream empty and the ratio 0.
    let compressed = encoder
        .write_all(bytes)
        .and_then(|()| encoder.finish())
        .map_or(0, |out| out.len());
    if compressed == 0 {
        return 0.0;
    }
    #[expect(
        clippy::cast_precision_loss,
        reason = "window texts are far below 2^52 bytes"
    )]
    let ratio = bytes.len() as f64 / compressed as f64;
    ratio
}

/// Python's `str.strip()` with no argument: it strips the characters `str.isspace` accepts,
/// which are Rust's `char::is_whitespace` plus U+001C..U+001F (the information separators).
#[must_use]
pub fn py_strip(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rules() -> FallbackOptions {
        FallbackOptions::faster_whisper_defaults()
    }

    fn quality(avg_logprob: f64, compression_ratio: f64, no_speech_prob: f64) -> Quality {
        Quality {
            avg_logprob,
            compression_ratio,
            no_speech_prob,
        }
    }

    #[test]
    fn repetitive_or_unlikely_results_fall_back() {
        assert!(quality(-0.5, 2.5, 0.0).needs_fallback(&rules()));
        assert!(quality(-1.5, 1.0, 0.0).needs_fallback(&rules()));
        assert!(!quality(-0.5, 2.4, 0.0).needs_fallback(&rules()));
        assert!(!quality(-1.0, 1.0, 0.0).needs_fallback(&rules()));
    }

    #[test]
    fn probable_silence_does_not_fall_back_even_when_repetitive() {
        assert!(!quality(-1.5, 3.0, 0.7).needs_fallback(&rules()));
        // A confident result is not silence: the repetition still triggers a fallback.
        assert!(quality(-0.5, 3.0, 0.7).needs_fallback(&rules()));
    }

    #[test]
    fn nan_log_probability_never_triggers_the_log_rule() {
        assert!(!quality(f64::NAN, 1.0, 0.9).needs_fallback(&rules()));
    }

    #[test]
    fn silence_is_skipped_unless_the_log_probability_is_high() {
        assert!(quality(-1.5, 1.0, 0.7).skip_as_silence(&rules()));
        assert!(!quality(-0.5, 1.0, 0.7).skip_as_silence(&rules()));
        assert!(!quality(-1.5, 1.0, 0.5).skip_as_silence(&rules()));
        let no_threshold = FallbackOptions {
            no_speech_threshold: None,
            ..rules()
        };
        assert!(!quality(-1.5, 1.0, 0.99).skip_as_silence(&no_threshold));
    }

    #[test]
    fn strip_follows_python_isspace() {
        assert_eq!(py_strip("\u{1f} a b\u{3000}\n"), "a b");
        assert_eq!(py_strip("\u{200b}x"), "\u{200b}x");
    }

    #[test]
    fn empty_text_has_ratio_zero() {
        assert_eq!(compression_ratio(""), 0.0);
    }
}
