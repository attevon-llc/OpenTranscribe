//! The logit rules, in CTranslate2's order.
//!
//! CTranslate2 4.8.4 builds the processor list in `make_logits_processors`
//! (`src/decoding.cc:1090-1120`): the no-speech capture (an "apply first" processor), the
//! repetition penalty, the n-gram ban, the suppressed tokens, the suppressed tokens at the first
//! step, then Whisper's timestamp rules (`src/models/whisper.cc:742-862`). Bans are collected in
//! a `DisableTokens` set and written as one value at the end, or earlier when the timestamp rule
//! needs a log-softmax (`src/decoding_utils.cc:19-34`); the repetition penalty is the only rule
//! that changes a logit's value, and it runs before any ban is written.
//!
//! "Generated" tokens are the tokens produced so far for this row, without the prompt: that is
//! what CTranslate2's `alive_seq` holds, and the step index equals its length.

use std::collections::BTreeSet;

use super::Arithmetic;
use crate::vocab::SpecialTokens;

/// The rules applied to every row of one window.
#[derive(Debug, Clone, PartialEq)]
pub struct LogitRules {
    /// Special token ids.
    pub special: SpecialTokens,
    /// Ids banned at every step.
    pub suppress: Vec<u32>,
    /// Ids banned at the first step only (CTranslate2's `suppress_ids_begin`); empty when
    /// `suppress_blank` is off.
    pub suppress_begin: Vec<u32>,
    /// Repetition penalty as CTranslate2 receives it (`f32`; 1 disables).
    pub repetition_penalty: f32,
    /// n-gram size that may not repeat; 0 disables.
    pub no_repeat_ngram_size: usize,
    /// `Some(max_initial_timestamp_index)` in timestamp mode, `None` when the prompt ends with
    /// `<|notimestamps|>`.
    pub timestamps: Option<u32>,
    /// Which CTranslate2 arithmetic to reproduce.
    pub arithmetic: Arithmetic,
}

impl LogitRules {
    /// Applies every rule to one row's logits in place; bans are written as
    /// [`Arithmetic::disabled`].
    pub fn apply(&self, generated: &[u32], logits: &mut [f32]) {
        for logit in logits.iter_mut() {
            *logit = self.arithmetic.round(*logit);
        }
        if (self.repetition_penalty - 1.0).abs() > 0.0 {
            self.penalise_repetitions(generated, logits);
        }
        let mut banned = vec![false; logits.len()];
        let mut ban = |token: u32| {
            if let Some(slot) = banned.get_mut(token as usize) {
                *slot = true;
            }
        };
        if self.no_repeat_ngram_size > 0 {
            no_repeat_ngram(generated, self.no_repeat_ngram_size, &mut ban);
        }
        self.suppress.iter().copied().for_each(&mut ban);
        if generated.is_empty() {
            self.suppress_begin.iter().copied().for_each(&mut ban);
        }
        if let Some(max_initial) = self.timestamps {
            self.timestamp_rules(generated, max_initial, logits, &mut banned);
        }
        self.write_bans(logits, &banned);
    }

    /// `RepetitionPenalty` (`src/decoding_utils.cc:37-63`, CPU primitive
    /// `src/cpu/primitives.cc:410-428`): each previously generated id's ORIGINAL logit is
    /// multiplied by the penalty when negative and divided by it otherwise, once per distinct
    /// id. Under FP16 the penalty itself is first rounded to half.
    fn penalise_repetitions(&self, generated: &[u32], logits: &mut [f32]) {
        let penalty = self.arithmetic.round(self.repetition_penalty);
        let distinct: BTreeSet<u32> = generated.iter().copied().collect();
        for token in distinct {
            if let Some(logit) = logits.get_mut(token as usize) {
                let value = *logit;
                let penalised = if value < 0.0 {
                    value * penalty
                } else {
                    value / penalty
                };
                *logit = self.arithmetic.round(penalised);
            }
        }
    }

    /// Whisper's `ApplyTimestampRules::apply` (`src/models/whisper.cc:764-845`).
    fn timestamp_rules(
        &self,
        generated: &[u32],
        max_initial: u32,
        logits: &mut [f32],
        banned: &mut [bool],
    ) {
        let s = self.special;
        ban_range(banned, s.no_timestamps..s.no_timestamps + 1);
        let check_probability = match generated {
            [] => {
                ban_range(banned, 0..s.timestamp_begin);
                let last_allowed = s.timestamp_begin.saturating_add(max_initial);
                ban_range(banned, last_allowed.saturating_add(1)..s.timestamp_end + 1);
                false
            }
            [.., last] if s.is_timestamp(*last) => {
                // A single first token has no penultimate: upstream reads the last one again.
                let penultimate = match generated {
                    [.., penultimate, _] => *penultimate,
                    _ => *last,
                };
                if s.is_timestamp(penultimate) {
                    ban_range(banned, s.timestamp_begin..s.timestamp_end + 1);
                    false
                } else {
                    ban_range(banned, 0..s.eot);
                    ban_range(banned, s.timestamp_begin..*last);
                    true
                }
            }
            [..] => {
                if let Some(previous) = generated.iter().rev().find(|t| s.is_timestamp(**t)) {
                    ban_range(banned, s.timestamp_begin..*previous + 1);
                }
                true
            }
        };
        if check_probability {
            self.write_bans(logits, banned);
            if self.timestamp_mass_wins(logits) {
                ban_range(banned, 0..s.timestamp_begin);
            }
        }
    }

    /// `should_sample_timestamp` (`src/models/whisper.cc:847-861`): the log-sum-exp of the
    /// timestamp log probabilities against the best non-timestamp one.
    fn timestamp_mass_wins(&self, logits: &[f32]) -> bool {
        let log_probs = self.log_softmax(logits);
        let split = (self.special.timestamp_begin as usize).min(log_probs.len());
        let (text, timestamps) = log_probs.split_at(split);
        let max_text = text.iter().copied().fold(f32::NEG_INFINITY, f32::max);
        logsumexp(timestamps) > max_text
    }

    fn write_bans(&self, logits: &mut [f32], banned: &[bool]) {
        let disabled = self.arithmetic.disabled();
        for (logit, _) in logits.iter_mut().zip(banned).filter(|(_, b)| **b) {
            *logit = disabled;
        }
    }

    /// The processed log-softmax of one row: [`Self::apply`] to `logits`, then
    /// [`Self::log_softmax`]. What the search decides from.
    #[must_use]
    pub fn log_probs(&self, generated: &[u32], mut logits: Vec<f32>) -> Vec<f32> {
        self.apply(generated, &mut logits);
        self.log_softmax(&logits)
    }

    /// CTranslate2's CPU log-softmax, `x + (-max - ln(sum(exp(x - max))))`
    /// (`src/cpu/kernels.cc:431-451`), each output rounded to the arithmetic's type.
    #[must_use]
    pub fn log_softmax(&self, logits: &[f32]) -> Vec<f32> {
        let max = logits.iter().copied().fold(f32::NEG_INFINITY, f32::max);
        let sum: f32 = logits.iter().map(|x| (x - max).exp()).sum();
        let shift = -max - sum.ln();
        logits
            .iter()
            .map(|x| self.arithmetic.round(x + shift))
            .collect()
    }

    /// The no-speech probability: softmax of the raw logits at the `<|startoftranscript|>`
    /// position, read at `<|nospeech|>` (`src/models/whisper.cc:129-143, 268-280`). No rule has been
    /// applied to these logits.
    #[must_use]
    pub(crate) fn no_speech_prob(&self, raw_logits_at_sot: &[f32]) -> f32 {
        let a = self.arithmetic;
        let rounded: Vec<f32> = raw_logits_at_sot.iter().map(|x| a.round(*x)).collect();
        let max = rounded.iter().copied().fold(f32::NEG_INFINITY, f32::max);
        let sum: f32 = rounded.iter().map(|x| (x - max).exp()).sum();
        rounded
            .get(self.special.no_speech as usize)
            .map_or(0.0, |x| a.round((x - max).exp() * (1.0 / sum)))
    }
}

fn ban_range(banned: &mut [bool], range: std::ops::Range<u32>) {
    for token in range {
        if let Some(slot) = banned.get_mut(token as usize) {
            *slot = true;
        }
    }
}

/// `reduce_logsumexp` (`src/cpu/kernels.cc:376-399`).
fn logsumexp(values: &[f32]) -> f32 {
    let max = values.iter().copied().fold(f32::NEG_INFINITY, f32::max);
    let sum: f32 = values.iter().map(|x| (x - max).exp()).sum();
    sum.ln() + max
}

/// `NoRepeatNgram` (`src/decoding_utils.cc:66-100`): every token that once followed the last
/// `n - 1` generated tokens is banned. With `n = 1` every generated token is banned.
fn no_repeat_ngram(generated: &[u32], n: usize, ban: &mut impl FnMut(u32)) {
    if generated.len() < n {
        return;
    }
    let needle = &generated[generated.len() + 1 - n..];
    let mut banned = BTreeSet::new();
    for start in 0..generated.len() {
        if start + n > generated.len() {
            break;
        }
        if generated[start..start + n - 1] == *needle {
            banned.insert(generated[start + n - 1]);
        }
    }
    banned.into_iter().for_each(ban);
}

#[cfg(test)]
#[path = "rules_tests.rs"]
mod tests;
