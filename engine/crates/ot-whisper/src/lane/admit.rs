//! What a window needs to start in a group: its validated plan, encoded as the group's `ctl`
//! record, and the rules every group of a lane shares.
//!
//! Everything that differs between windows sits in device memory (`ctl`, `flags`, the
//! prompt), never in launch arguments. The suppress lists, the special tokens, the n-gram rule
//! and the arithmetic are the same for every group of a lane ([`LaneRules`]): windows that
//! differ there never share a lane, as items with different compatibility keys never share a
//! batch in the engine's batcher (the engine's `BatcherCore<T, K>`).

use super::LaneError;
use super::state::{LaneShape, ctl};
use crate::input::WindowSource;
use crate::reference::search::{
    Arithmetic, BeamParams, Choice, LogitRules, Mode, RowRule, SampleKey, WindowPlan, WindowSearch,
};
use crate::vocab::SpecialTokens;

/// A window to decode in a lane.
#[derive(Debug, Clone)]
pub struct LaneWindow<T> {
    /// What the window is decoded from: host features, or PCM already on the device.
    pub input: WindowSource,
    /// Prompt token ids, from `<|startofprev|>` or `<|startoftranscript|>` to the last task token,
    /// then any text prefix the decode continues after.
    pub prompt: Vec<u32>,
    /// The search.
    pub search: WindowSearch,
    /// Word-timing alignment of the best hypothesis, when wanted.
    pub align: Option<AlignRequest>,
    /// Capture the alignment heads' cross-attention at every position the row feeds while it
    /// decodes, and return it with the result ([`crate::align::HeadAttention`]). Only a greedy
    /// window without an alignment replay takes it (the replay writes the same buffer); a
    /// window without it costs the lane nothing.
    pub capture: bool,
    /// The caller's tag, returned with the result.
    pub tag: T,
}

/// What the alignment replay of a window needs: `sot_sequence` and `num_frames` of
/// faster-whisper's `find_alignment` call (`faster_whisper/transcribe.py:1709-1715` at v1.2.1).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AlignRequest {
    /// The start sequence, `<|startoftranscript|>` and the language and task tokens; the replay
    /// feeds it, `<|notimestamps|>`, the text tokens and `<|endoftext|>`.
    pub start_sequence: Vec<u32>,
    /// Mel frames of the window's audio, `ceil(duration) × 100` in the batched pipeline; the
    /// matrix covers `num_frames / 2` encoder frames, at most the model's.
    pub num_frames: usize,
}

/// The logit rules every group of a lane shares: [`LogitRules`] without the per-window
/// repetition penalty and timestamp mode.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LaneRules {
    /// Special token ids.
    pub special: SpecialTokens,
    /// Ids banned at every step.
    pub suppress: Vec<u32>,
    /// Ids banned at the first step.
    pub suppress_begin: Vec<u32>,
    /// n-gram size that may not repeat; 0 disables.
    pub no_repeat_ngram_size: usize,
    /// Which CTranslate2 arithmetic to reproduce.
    pub arithmetic: Arithmetic,
}

impl LaneRules {
    /// The shared part of `rules`.
    #[must_use]
    pub fn of(rules: &LogitRules) -> Self {
        Self {
            special: rules.special,
            suppress: rules.suppress.clone(),
            suppress_begin: rules.suppress_begin.clone(),
            no_repeat_ngram_size: rules.no_repeat_ngram_size,
            arithmetic: rules.arithmetic,
        }
    }

    /// The full rules of a group.
    #[must_use]
    pub fn with(&self, repetition_penalty: f32, timestamps: Option<u32>) -> LogitRules {
        LogitRules {
            special: self.special,
            suppress: self.suppress.clone(),
            suppress_begin: self.suppress_begin.clone(),
            repetition_penalty,
            no_repeat_ngram_size: self.no_repeat_ngram_size,
            timestamps,
            arithmetic: self.arithmetic,
        }
    }
}

/// A group's `ctl` record, decoded.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct GroupCtl {
    /// [`ctl::MODE_BEAM`], [`ctl::MODE_GREEDY`] or [`ctl::MODE_SAMPLE`].
    pub mode: u32,
    /// Beams or rows used.
    pub width: u32,
    /// Sampling temperature (0 otherwise).
    pub temperature: f32,
    /// Repetition penalty (1 disables).
    pub repetition_penalty: f32,
    /// Sampling seed.
    pub seed: u64,
    /// Decoding steps allowed.
    pub step_limit: u32,
    /// Length penalty.
    pub length_penalty: f32,
    /// `round(W × patience)` for a beam window.
    pub candidates: u32,
    /// Hypotheses returned.
    pub num_hypotheses: u32,
    /// Index of `<|startoftranscript|>` in the prompt.
    pub sot_index: u32,
    /// Max initial timestamp index.
    pub max_initial_timestamp: u32,
    /// Window index of the sampling key.
    pub window: u32,
}

/// `usize` to a `ctl` word; every value admitted is far below `u32::MAX` (the context is 448).
fn word(value: usize) -> u32 {
    u32::try_from(value).unwrap_or(u32::MAX)
}

impl GroupCtl {
    /// The record for a validated plan.
    #[must_use]
    pub fn from_plan(plan: &WindowPlan, search: &WindowSearch) -> Self {
        let mut c = Self {
            mode: ctl::MODE_GREEDY,
            width: word(plan.mode.rows()),
            temperature: 0.0,
            repetition_penalty: plan.rules.repetition_penalty,
            seed: 0,
            step_limit: word(plan.step_limit),
            length_penalty: plan.length_penalty,
            candidates: 1,
            num_hypotheses: 1,
            sot_index: word(plan.layout.sot_index),
            max_initial_timestamp: search.max_initial_timestamp_index,
            window: 0,
        };
        match &plan.mode {
            Mode::Beam(p) => {
                c.mode = ctl::MODE_BEAM;
                c.candidates = word(p.max_candidates);
                c.num_hypotheses = word(p.num_hypotheses);
            }
            Mode::Rows(choices) => {
                c.num_hypotheses = c.width;
                if let Some(Choice::Sample { temperature, key }) = choices.first() {
                    c.mode = ctl::MODE_SAMPLE;
                    c.temperature = *temperature;
                    c.seed = key.seed;
                    c.window = key.window;
                }
            }
        }
        c
    }

    /// The record as device words.
    #[must_use]
    pub fn to_words(self) -> [u32; ctl::WORDS] {
        let mut w = [0u32; ctl::WORDS];
        w[ctl::WIDTH] = self.width;
        w[ctl::TEMPERATURE] = self.temperature.to_bits();
        w[ctl::REPETITION_PENALTY] = self.repetition_penalty.to_bits();
        let [s0, s1, s2, s3, s4, s5, s6, s7] = self.seed.to_le_bytes();
        w[ctl::SEED_LO] = u32::from_le_bytes([s0, s1, s2, s3]);
        w[ctl::SEED_HI] = u32::from_le_bytes([s4, s5, s6, s7]);
        w[ctl::MAX_LENGTH] = self.step_limit;
        w[ctl::LENGTH_PENALTY] = self.length_penalty.to_bits();
        w[ctl::CANDIDATES] = self.candidates;
        w[ctl::NUM_HYPOTHESES] = self.num_hypotheses;
        w[ctl::SOT_INDEX] = self.sot_index;
        w[ctl::MAX_INITIAL_TIMESTAMP] = self.max_initial_timestamp;
        w[ctl::WINDOW] = self.window;
        w[ctl::MODE] = self.mode;
        w
    }

    /// Decodes device words.
    #[must_use]
    pub fn from_words(w: &[u32; ctl::WORDS]) -> Self {
        Self {
            mode: w[ctl::MODE],
            width: w[ctl::WIDTH],
            temperature: f32::from_bits(w[ctl::TEMPERATURE]),
            repetition_penalty: f32::from_bits(w[ctl::REPETITION_PENALTY]),
            seed: u64::from(w[ctl::SEED_LO]) | (u64::from(w[ctl::SEED_HI]) << 32),
            step_limit: w[ctl::MAX_LENGTH],
            length_penalty: f32::from_bits(w[ctl::LENGTH_PENALTY]),
            candidates: w[ctl::CANDIDATES],
            num_hypotheses: w[ctl::NUM_HYPOTHESES],
            sot_index: w[ctl::SOT_INDEX],
            max_initial_timestamp: w[ctl::MAX_INITIAL_TIMESTAMP],
            window: w[ctl::WINDOW],
        }
    }

    /// Beam parameters of a beam group.
    #[must_use]
    pub fn beam_params(&self, rules: &LaneRules) -> BeamParams {
        BeamParams {
            width: self.width as usize,
            max_candidates: self.candidates as usize,
            length_penalty: self.length_penalty,
            num_hypotheses: self.num_hypotheses as usize,
            step_limit: self.step_limit as usize,
            eot: rules.special.eot,
            arithmetic: rules.arithmetic,
        }
    }

    /// The rule of row `row` of a greedy or sampled group.
    #[must_use]
    pub fn row_rule(&self, rules: &LaneRules, row: usize) -> RowRule {
        let choice = if self.mode == ctl::MODE_SAMPLE {
            Choice::Sample {
                temperature: self.temperature,
                key: SampleKey {
                    seed: self.seed,
                    window: self.window,
                    row: word(row),
                },
            }
        } else {
            Choice::Best
        };
        RowRule {
            choice,
            eot: rules.special.eot,
            step_limit: self.step_limit as usize,
            arithmetic: rules.arithmetic,
        }
    }
}

/// Checks that a planned window with a prompt of `prompt_len` tokens fits a lane of `shape`
/// with `rules`.
///
/// # Errors
///
/// [`LaneError::Fit`] when its rules differ from the lane's, it needs more rows or finished
/// candidates than a group has, or its prompt and steps exceed the lane's positions.
pub fn check_fit(
    plan: &WindowPlan,
    prompt_len: usize,
    shape: &LaneShape,
    rules: &LaneRules,
) -> Result<(), LaneError> {
    if LaneRules::of(&plan.rules) != *rules {
        return Err(LaneError::Fit(
            "its suppress lists, special tokens, n-gram rule or arithmetic differ from the lane's"
                .into(),
        ));
    }
    let rows = plan.mode.rows();
    if rows > shape.width {
        return Err(LaneError::Fit(format!(
            "{rows} rows for groups of {}",
            shape.width
        )));
    }
    if let Mode::Beam(p) = &plan.mode
        && p.max_candidates + p.width - 1 > shape.finished_slots()
    {
        return Err(LaneError::Fit(format!(
            "{} finished candidates for {} slots",
            p.max_candidates + p.width - 1,
            shape.finished_slots()
        )));
    }
    // The last decision is at position `prompt_len - 1 + step_limit - 1` and writes its token
    // one further.
    let needed = prompt_len + plan.step_limit;
    if needed > shape.positions {
        return Err(LaneError::Fit(format!(
            "{needed} positions for rows of {}",
            shape.positions
        )));
    }
    Ok(())
}

/// Why a window that asks to capture its decode ([`LaneWindow::capture`]) does not fit: only one
/// greedy row is captured (a group's first row is the one with a capture buffer, and beams move
/// between rows), never beside an alignment replay, and only in a lane that captures.
pub(super) fn check_capture(
    plan: &WindowPlan,
    align: bool,
    shape: &LaneShape,
) -> Result<(), LaneError> {
    let greedy = matches!(&plan.mode, Mode::Rows(c) if matches!(c.as_slice(), [Choice::Best]));
    if !greedy {
        return Err(LaneError::Fit(
            "only a greedy window can capture its decode".into(),
        ));
    }
    if align {
        return Err(LaneError::Fit(
            "a window either captures its decode or replays for alignment, not both".into(),
        ));
    }
    if !shape.aligns() {
        return Err(LaneError::Fit(
            "the window asks for a capture and the lane captures no alignment heads".into(),
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_ctl_record_survives_the_device_words() {
        let c = GroupCtl {
            mode: ctl::MODE_SAMPLE,
            width: 5,
            temperature: 0.4,
            repetition_penalty: 1.1,
            seed: 0x0123_4567_89AB_CDEF,
            step_limit: 224,
            length_penalty: 1.0,
            candidates: 5,
            num_hypotheses: 5,
            sot_index: 3,
            max_initial_timestamp: 50,
            window: 17,
        };
        assert_eq!(GroupCtl::from_words(&c.to_words()), c);
    }
}
