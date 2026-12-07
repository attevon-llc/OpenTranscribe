//! [`EndpointConfig`]: the knobs of the shared endpointer, and what makes them invalid.

use super::vad_iter::VadIterParams;

/// Why an [`EndpointConfig`] was refused.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum EndpointError {
    /// A value is outside what it can mean.
    #[error("endpoint config: {field} {reason}")]
    Invalid {
        /// The setting.
        field: &'static str,
        /// What is wrong with it.
        reason: &'static str,
    },
}

/// Speech start and end (Silero's iterator), the three endpoint rules (sherpa-onnx) and the
/// pre-roll the voice activity controller keeps (whisper_streaming).
///
/// The defaults are the references': Silero's 100 ms of silence and 30 ms of padding, sherpa's
/// 2.4 s, 1.2 s and 20 s. The live engines override `min_silence_ms` and `rule2_silence_s`
/// (plan section 2.2, V-2: 320 ms and 0.32 s streaming, 600 ms and 0.6 s re-decode).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EndpointConfig {
    /// The Silero iterator's parameters.
    pub vad: VadIterParams,
    /// Rule 1: trailing silence that ends an utterance even if nothing was decoded, s.
    pub rule1_silence_s: f32,
    /// Rule 2: trailing silence that ends an utterance after something was decoded, s.
    pub rule2_silence_s: f32,
    /// Rule 3: the longest an utterance may grow, s.
    pub rule3_max_utterance_s: f32,
    /// Audio kept before a speech start while outside speech, s.
    pub preroll_s: f32,
}

impl Default for EndpointConfig {
    fn default() -> Self {
        Self {
            vad: VadIterParams::default(),
            rule1_silence_s: 2.4,
            rule2_silence_s: 1.2,
            rule3_max_utterance_s: 20.0,
            preroll_s: 1.0,
        }
    }
}

impl EndpointConfig {
    /// Checks every value.
    ///
    /// # Errors
    ///
    /// [`EndpointError::Invalid`] naming the first setting that is not finite, not in range, or
    /// (for the negative threshold) above the speech threshold.
    pub fn validate(&self) -> Result<(), EndpointError> {
        let unit = |v: f64| v.is_finite() && v > 0.0 && v <= 1.0;
        if !unit(self.vad.threshold) {
            return invalid("vad.threshold", "must be in (0, 1]");
        }
        if let Some(neg) = self.vad.neg_threshold
            && (!unit(neg) || neg > self.vad.threshold)
        {
            return invalid("vad.neg_threshold", "must be in (0, threshold]");
        }
        let seconds = |v: f32| v.is_finite() && v >= 0.0;
        if !seconds(self.rule1_silence_s) {
            return invalid("rule1_silence_s", "must be finite and not negative");
        }
        if !seconds(self.rule2_silence_s) {
            return invalid("rule2_silence_s", "must be finite and not negative");
        }
        if !(self.rule3_max_utterance_s.is_finite() && self.rule3_max_utterance_s > 0.0) {
            return invalid("rule3_max_utterance_s", "must be finite and positive");
        }
        if !seconds(self.preroll_s) {
            return invalid("preroll_s", "must be finite and not negative");
        }
        Ok(())
    }
}

fn invalid(field: &'static str, reason: &'static str) -> Result<(), EndpointError> {
    Err(EndpointError::Invalid { field, reason })
}
