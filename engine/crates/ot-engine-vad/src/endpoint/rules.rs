//! [`Rules`]: sherpa-onnx's three endpoint rules.
//!
//! A port of `Endpoint::IsEndpoint` and `RuleActivated` from `k2-fsa/sherpa-onnx`
//! (`sherpa-onnx/csrc/endpoint.cc`, defaults in `endpoint.h`, commit
//! `f9313978dfe31778941f8b14d64903dfb03b8cd0`, Apache-2.0), which is Kaldi's rule set:
//!
//! 1. 2.4 s of trailing silence, even if nothing was decoded;
//! 2. 1.2 s of trailing silence after something was decoded;
//! 3. the utterance reached 20 s, whatever it contains.
//!
//! Any rule that activates ends the utterance. Comparisons are in `f32`, as the C++ `float`s are.
//!
//! Parity: `tests/endpoint_rules.rs` checks every row of `tests/fixtures/live/endpoint_rules.json`
//! (`scripts/live_goldens/gen_endpoint_rules.py`, which reads the defaults out of `endpoint.h`).
//!
//! # Deviations
//!
//! The thresholds are inputs ([`Rules::new`]), not constants: the live engines set rule 2 per
//! engine (plan section 2.2, V-2). Where the reference derives "contains non-silence" from its
//! decoder's blank frames, the caller says it ([`RuleInput`]); the endpointer passes whether the
//! recogniser has produced a word.

/// An endpoint rule; the number is the one sherpa-onnx and the plan use.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rule {
    /// Rule 1: long trailing silence, even with nothing decoded.
    SilenceTimeout,
    /// Rule 2: trailing silence after something was decoded.
    SilenceAfterSpeech,
    /// Rule 3: the utterance reached its maximum length.
    MaxUtterance,
}

impl Rule {
    /// 1, 2 or 3.
    #[must_use]
    pub fn number(self) -> u8 {
        match self {
            Self::SilenceTimeout => 1,
            Self::SilenceAfterSpeech => 2,
            Self::MaxUtterance => 3,
        }
    }
}

/// What the rules look at, in seconds.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RuleInput {
    /// Something other than silence was decoded in this utterance.
    pub contains_nonsilence: bool,
    /// Silence at the end of the utterance.
    pub trailing_silence_s: f32,
    /// Length of the utterance.
    pub utterance_s: f32,
}

#[derive(Debug, Clone, Copy, PartialEq)]
struct RuleSpec {
    must_contain_nonsilence: bool,
    min_trailing_silence: f32,
    min_utterance_length: f32,
}

impl RuleSpec {
    /// `RuleActivated`, endpoint.cc lines 15-28.
    fn activated(&self, input: &RuleInput) -> bool {
        (input.contains_nonsilence || !self.must_contain_nonsilence)
            && input.trailing_silence_s >= self.min_trailing_silence
            && input.utterance_s >= self.min_utterance_length
    }
}

/// The three rules.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Rules {
    rules: [RuleSpec; 3],
}

impl Rules {
    /// Rules with the given thresholds; sherpa-onnx's defaults are 2.4, 1.2 and 20.
    #[must_use]
    pub fn new(rule1_silence_s: f32, rule2_silence_s: f32, rule3_max_utterance_s: f32) -> Self {
        Self {
            rules: [
                RuleSpec {
                    must_contain_nonsilence: false,
                    min_trailing_silence: rule1_silence_s,
                    min_utterance_length: 0.0,
                },
                RuleSpec {
                    must_contain_nonsilence: true,
                    min_trailing_silence: rule2_silence_s,
                    min_utterance_length: 0.0,
                },
                RuleSpec {
                    must_contain_nonsilence: false,
                    min_trailing_silence: 0.0,
                    min_utterance_length: rule3_max_utterance_s,
                },
            ],
        }
    }

    /// Which rules activate, in rule order.
    #[must_use]
    pub fn activated(&self, input: &RuleInput) -> [bool; 3] {
        self.rules.map(|r| r.activated(input))
    }

    /// The first rule that activates; `Some` is an endpoint (`IsEndpoint`).
    #[must_use]
    pub fn first(&self, input: &RuleInput) -> Option<Rule> {
        let [one, two, three] = self.activated(input);
        if one {
            Some(Rule::SilenceTimeout)
        } else if two {
            Some(Rule::SilenceAfterSpeech)
        } else if three {
            Some(Rule::MaxUtterance)
        } else {
            None
        }
    }
}
