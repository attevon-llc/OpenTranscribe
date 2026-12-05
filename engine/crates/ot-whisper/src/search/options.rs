//! Decode options: v0.7.0's option surface, validated.
//!
//! LN-D maps the engine's `DecodeOptions` ([W2 §2.4]) onto [`DecodeOptions`]. Values are kept in
//! the types the Python API receives them in (`f64`) and narrowed to `f32` exactly where
//! CTranslate2's pybind layer narrows them, so a threshold such as 2.4 compares as faster-whisper
//! compares it.
//!
//! Options this runtime does not implement are **rejected** by [`DecodeOptions::validate`], never
//! dropped: a hard `prefix` and `condition_on_previous_text` (plan section 2.1; sequential
//! seek-based long-form is not in v0.8.0).
//!
//! `no_repeat_ngram_size` is **accepted**: the reference implements it and the device rules
//! kernel (`wsearch_rules`, LN-B4) runs it, as a lane-wide rule, so it is supported end to end
//! (LN-B4's decision of 2026-12-05, which supersedes plan section 2.1's exclusion).

use super::DecodeError;

/// The widest beam the device search supports (plan section 2.1).
pub const MAX_BEAM_SIZE: u32 = 8;

/// Whisper's decoder context, `max_target_positions`.
pub const MAX_TARGET_POSITIONS: u32 = 448;

/// When a window is decoded again at a higher temperature (faster-whisper
/// `generate_with_fallback`, `transcribe.py:1402-1530`).
#[derive(Debug, Clone, PartialEq)]
pub struct FallbackOptions {
    /// Temperatures tried in order; `0.0` means beam search (or greedy at beam size 1).
    pub temperatures: Vec<f64>,
    /// Number of sampled candidates at a temperature above zero.
    pub best_of: u32,
    /// A result whose compression ratio is above this is too repetitive.
    pub compression_ratio_threshold: Option<f64>,
    /// A result whose average log probability is below this is too unlikely.
    pub log_prob_threshold: Option<f64>,
    /// Above this no-speech probability, a low-probability result counts as silence.
    pub no_speech_threshold: Option<f64>,
}

impl FallbackOptions {
    /// faster-whisper 1.2.1's `WhisperModel.transcribe` defaults (`transcribe.py:747-787`).
    #[must_use]
    pub fn faster_whisper_defaults() -> Self {
        Self {
            temperatures: vec![0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
            best_of: 5,
            compression_ratio_threshold: Some(2.4),
            log_prob_threshold: Some(-1.0),
            no_speech_threshold: Some(0.6),
        }
    }
}

/// Everything that shapes how one window is decoded.
#[derive(Debug, Clone, PartialEq)]
pub struct DecodeOptions {
    /// Beam width; 1 is greedy search.
    pub beam_size: u32,
    /// Beam patience: a window ends after `round(beam_size × patience)` finished candidates.
    pub patience: f64,
    /// Exponent of the length normalisation of the final score.
    pub length_penalty: f64,
    /// Penalty on the logits of tokens already generated (> 1 penalises).
    pub repetition_penalty: f64,
    /// Forbid repeating an n-gram of this size; 0 disables. Supported on the device
    /// (`wsearch_rules`); a lane serves one value, so windows with different sizes take
    /// different lanes.
    pub no_repeat_ngram_size: u32,
    /// Limit on new tokens; `None` lets the decoder use its context.
    pub max_new_tokens: Option<u32>,
    /// Suppress a blank and `<|endoftext|>` at the first sampled position.
    pub suppress_blank: bool,
    /// Token ids suppressed at every step, already resolved by the tokenizer (faster-whisper's
    /// `get_suppressed_tokens`, `transcribe.py:1884-1907`).
    pub suppress_tokens: Vec<u32>,
    /// Index of the latest timestamp token allowed first.
    pub max_initial_timestamp_index: u32,
    /// Temperature fallback; `None` is the batched pipeline's behaviour (plan F12).
    pub fallback: Option<FallbackOptions>,
    /// Skip silence before a probable hallucination; needs word timestamps.
    pub hallucination_silence_threshold: Option<f64>,
    /// Whether word timestamps are computed for this request.
    pub word_timestamps: bool,
    /// A hard decoder prefix. Not supported: must be empty.
    pub prefix: Vec<u32>,
    /// Sequential conditioning on the previous window. Not supported: must be false.
    pub condition_on_previous_text: bool,
}

impl DecodeOptions {
    /// What v0.7.0 runs: faster-whisper 1.2.1's batched pipeline with its defaults
    /// (`BatchedInferencePipeline.transcribe`, `transcribe.py:254-298, 519-552`).
    ///
    /// The batched pipeline decodes at `temperatures[0]` only and never applies the quality
    /// thresholds, and it overwrites `hallucination_silence_threshold` with `None`, so this has
    /// no fallback and no hallucination rule (plan F12). It also never passes
    /// `max_initial_timestamp_index`, so CTranslate2's default of 50 applies.
    #[must_use]
    pub fn faster_whisper_batched(suppress_tokens: Vec<u32>) -> Self {
        Self {
            beam_size: 5,
            patience: 1.0,
            length_penalty: 1.0,
            repetition_penalty: 1.0,
            no_repeat_ngram_size: 0,
            max_new_tokens: None,
            suppress_blank: true,
            suppress_tokens,
            max_initial_timestamp_index: 50,
            fallback: None,
            hallucination_silence_threshold: None,
            word_timestamps: false,
            prefix: Vec::new(),
            condition_on_previous_text: false,
        }
    }

    /// Checks every option against what this runtime and CTranslate2 accept
    /// (`src/decoding.cc:1023-1064` at v4.8.4).
    ///
    /// # Errors
    ///
    /// [`DecodeError::Unsupported`] for an option this runtime does not implement and
    /// [`DecodeError::Invalid`] for a value out of range.
    pub fn validate(&self) -> Result<(), DecodeError> {
        if !self.prefix.is_empty() {
            return Err(DecodeError::Unsupported(
                "prefix: a hard decoder prefix is not supported by the batched native runtime",
            ));
        }
        if self.condition_on_previous_text {
            return Err(DecodeError::Unsupported(
                "condition_on_previous_text: sequential long-form decoding is not in v0.8.0",
            ));
        }
        if self.beam_size == 0 || self.beam_size > MAX_BEAM_SIZE {
            return Err(DecodeError::Invalid("beam_size must be in 1..=8"));
        }
        if !(self.patience.is_finite() && self.patience > 0.0) {
            return Err(DecodeError::Invalid("patience must be > 0"));
        }
        if !self.length_penalty.is_finite() {
            return Err(DecodeError::Invalid("length_penalty must be finite"));
        }
        if !(self.repetition_penalty.is_finite() && self.repetition_penalty > 0.0) {
            return Err(DecodeError::Invalid("repetition_penalty must be > 0"));
        }
        if self.max_new_tokens == Some(0) {
            return Err(DecodeError::Invalid("max_new_tokens must be > 0"));
        }
        if let Some(threshold) = self.hallucination_silence_threshold {
            if !self.word_timestamps {
                return Err(DecodeError::Invalid(
                    "hallucination_silence_threshold needs word timestamps",
                ));
            }
            if !(threshold.is_finite() && threshold >= 0.0) {
                return Err(DecodeError::Invalid(
                    "hallucination_silence_threshold must be >= 0",
                ));
            }
        }
        if let Some(fallback) = &self.fallback {
            validate_fallback(fallback)?;
        }
        Ok(())
    }
}

fn validate_fallback(fallback: &FallbackOptions) -> Result<(), DecodeError> {
    if fallback.temperatures.is_empty() {
        return Err(DecodeError::Invalid(
            "fallback needs at least one temperature",
        ));
    }
    if fallback
        .temperatures
        .iter()
        .any(|t| !(t.is_finite() && *t >= 0.0))
    {
        return Err(DecodeError::Invalid("temperatures must be finite and >= 0"));
    }
    if fallback.best_of == 0 {
        return Err(DecodeError::Invalid("best_of must be > 0"));
    }
    let thresholds = [
        fallback.compression_ratio_threshold,
        fallback.log_prob_threshold,
        fallback.no_speech_threshold,
    ];
    if thresholds.iter().flatten().any(|t| t.is_nan()) {
        return Err(DecodeError::Invalid("a quality threshold is NaN"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn batched() -> DecodeOptions {
        DecodeOptions::faster_whisper_batched(vec![1, 2])
    }

    #[test]
    fn the_batched_defaults_validate() {
        assert_eq!(batched().validate(), Ok(()));
    }

    #[test]
    fn a_prefix_is_rejected_not_dropped() {
        let options = DecodeOptions {
            prefix: vec![7],
            ..batched()
        };
        assert!(matches!(
            options.validate(),
            Err(DecodeError::Unsupported(m)) if m.starts_with("prefix")
        ));
    }

    #[test]
    fn conditioning_on_previous_text_is_rejected() {
        let options = DecodeOptions {
            condition_on_previous_text: true,
            ..batched()
        };
        assert!(matches!(
            options.validate(),
            Err(DecodeError::Unsupported(m)) if m.starts_with("condition_on_previous_text")
        ));
    }

    #[test]
    fn no_repeat_ngram_size_is_accepted_because_the_device_runs_it() {
        for size in [1, 2, 3, 447] {
            let options = DecodeOptions {
                no_repeat_ngram_size: size,
                ..batched()
            };
            assert_eq!(options.validate(), Ok(()), "size {size}");
        }
    }

    #[test]
    fn out_of_range_values_are_rejected() {
        let bad = [
            DecodeOptions {
                beam_size: 0,
                ..batched()
            },
            DecodeOptions {
                beam_size: 9,
                ..batched()
            },
            DecodeOptions {
                patience: 0.0,
                ..batched()
            },
            DecodeOptions {
                length_penalty: f64::NAN,
                ..batched()
            },
            DecodeOptions {
                repetition_penalty: 0.0,
                ..batched()
            },
            DecodeOptions {
                max_new_tokens: Some(0),
                ..batched()
            },
            DecodeOptions {
                hallucination_silence_threshold: Some(2.0),
                ..batched()
            },
            DecodeOptions {
                fallback: Some(FallbackOptions {
                    temperatures: vec![],
                    ..FallbackOptions::faster_whisper_defaults()
                }),
                ..batched()
            },
            DecodeOptions {
                fallback: Some(FallbackOptions {
                    best_of: 0,
                    ..FallbackOptions::faster_whisper_defaults()
                }),
                ..batched()
            },
        ];
        for options in bad {
            assert!(
                matches!(options.validate(), Err(DecodeError::Invalid(_))),
                "{options:?} validated"
            );
        }
    }

    #[test]
    fn hallucination_threshold_is_accepted_with_word_timestamps() {
        let options = DecodeOptions {
            hallucination_silence_threshold: Some(2.0),
            word_timestamps: true,
            fallback: Some(FallbackOptions::faster_whisper_defaults()),
            ..batched()
        };
        assert_eq!(options.validate(), Ok(()));
    }
}
