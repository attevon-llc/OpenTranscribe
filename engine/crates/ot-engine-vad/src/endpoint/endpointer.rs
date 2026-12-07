//! [`Endpointer`]: the one place a live session decides where speech and utterances end.
//!
//! Every live engine takes an `Endpointer` instead of keeping its own silence timer. It feeds the
//! speech probability of each 512-sample window to Silero's iterator ([`VadIterator`]) for speech
//! start and end, and asks sherpa-onnx's three rules ([`Rules`]) whether the utterance is over,
//! with the trailing silence taken from the iterator. It also says how much audio the session
//! must keep: from the speech start while in speech, otherwise only the pre-roll, as
//! whisper_streaming's voice activity controller does.

use super::config::{EndpointConfig, EndpointError};
use super::rules::{Rule, RuleInput, Rules};
use super::vad_iter::{VadEvent, VadIterator};
use crate::frames::SAMPLE_RATE;

/// What one window did.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Tick {
    /// A speech start or end the iterator reported on this window.
    pub vad: Option<VadEvent>,
    /// The rule that ended the utterance on this window; the next utterance begins here.
    pub endpoint: Option<Rule>,
}

/// Speech boundaries and utterance endpoints over one session's probability stream.
#[derive(Debug, Clone)]
pub struct Endpointer {
    vad: VadIterator,
    rules: Rules,
    preroll_samples: u64,
    utterance_start: u64,
    speech_start: Option<u64>,
}

impl Endpointer {
    /// A new endpointer at sample 0.
    ///
    /// # Errors
    ///
    /// [`EndpointError`] when `config` does not validate.
    pub fn new(config: &EndpointConfig) -> Result<Self, EndpointError> {
        config.validate()?;
        let preroll = f64::from(config.preroll_s) * f64::from(SAMPLE_RATE);
        Ok(Self {
            vad: VadIterator::new(&config.vad),
            rules: Rules::new(
                config.rule1_silence_s,
                config.rule2_silence_s,
                config.rule3_max_utterance_s,
            ),
            preroll_samples: preroll.round() as u64,
            utterance_start: 0,
            speech_start: None,
        })
    }

    /// Feeds the next window's speech probability.
    ///
    /// `decoded_something` is whether the recogniser has produced a word in the current
    /// utterance; rule 2 needs it. The caller clears it when a [`Tick`] carries an endpoint.
    pub fn push(&mut self, probability: f32, decoded_something: bool) -> Tick {
        let vad = self.vad.push(probability);
        match vad {
            Some(VadEvent::Start(sample)) => self.speech_start = Some(sample),
            Some(VadEvent::End(_)) => self.speech_start = None,
            None => {}
        }
        let now = self.vad.current_sample();
        let utterance = now - self.utterance_start;
        let trailing = self.vad.trailing_silence_samples().min(utterance);
        let endpoint = self.rules.first(&RuleInput {
            contains_nonsilence: decoded_something,
            trailing_silence_s: seconds(trailing),
            utterance_s: seconds(utterance),
        });
        if endpoint.is_some() {
            self.utterance_start = now;
        }
        Tick { vad, endpoint }
    }

    /// The first sample the session still needs: the speech start while in speech, otherwise the
    /// pre-roll before now.
    #[must_use]
    pub fn keep_from(&self) -> u64 {
        self.speech_start.unwrap_or_else(|| {
            self.vad
                .current_sample()
                .saturating_sub(self.preroll_samples)
        })
    }

    /// Samples consumed so far.
    #[must_use]
    pub fn current_sample(&self) -> u64 {
        self.vad.current_sample()
    }
}

fn seconds(samples: u64) -> f32 {
    (samples as f64 / f64::from(SAMPLE_RATE)) as f32
}
