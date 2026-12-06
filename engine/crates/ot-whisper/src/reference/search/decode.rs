//! A whole window decoded on the host from any [`LogitSource`]: the semantic reference the
//! device lane (LN-C2) and the search kernels (LN-B4) are compared with.
//!
//! The prompt is read as CTranslate2's `WhisperReplica::generate` reads it
//! (`src/models/whisper.cc:146-190, 233-371`): the tokens up to `<|startoftranscript|>` and its
//! task tokens (every id from `<|startoftranscript|>` to `<|notimestamps|>`) are the prompt;
//! anything after them would be a hard prefix, which this runtime rejects. Timestamp mode is on
//! unless the prompt ends with `<|notimestamps|>`. The no-speech probability is read at the
//! `<|startoftranscript|>` position.

use super::beam::{BeamGroup, BeamParams};
use super::greedy::{Choice, Row};
use super::rules::LogitRules;
use super::sample::SampleKey;
use crate::search::DecodeError;
use crate::search::finish::{Hypothesis, finalize, step_limit};

/// Next-token logits for a token sequence (prompt followed by generated tokens).
pub trait LogitSource {
    /// Raw logits after the last token of `tokens`, one per vocabulary id.
    fn logits(&mut self, tokens: &[u32]) -> Vec<f32>;
}

/// The search strategy of one decoding attempt (faster-whisper picks it per temperature,
/// `transcribe.py:1433-1444`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Strategy {
    /// Beam search; width 1 is greedy search (CTranslate2 switches to `GreedySearch`).
    Beam {
        /// Beam width.
        width: usize,
        /// Patience factor as CTranslate2 receives it.
        patience: f32,
    },
    /// `best_of` sampled rows at `temperature`.
    Sample {
        /// Sampling temperature (> 0).
        temperature: f32,
        /// Number of sampled rows; all are returned, best first.
        best_of: usize,
        /// Request seed.
        seed: u64,
        /// Window index, part of the draw key.
        window: u32,
    },
}

/// Everything one window's search needs besides the prompt.
#[derive(Debug, Clone, PartialEq)]
pub struct WindowSearch {
    /// Logit rules; `timestamps` is overwritten from the prompt.
    pub rules: LogitRules,
    /// The strategy.
    pub strategy: Strategy,
    /// Length penalty as CTranslate2 receives it.
    pub length_penalty: f32,
    /// New-token limit, as faster-whisper's `max_new_tokens`.
    pub max_new_tokens: Option<u32>,
    /// Max initial timestamp index used in timestamp mode.
    pub max_initial_timestamp_index: u32,
    /// Hypotheses a beam search returns (faster-whisper asks for 1); sampling returns all
    /// `best_of` rows.
    pub num_hypotheses: usize,
    /// The window is a language detection, CTranslate2's `detect_language` and not its
    /// `generate`: the prompt is `<|startoftranscript|>` alone and the one token chosen after it
    /// is the language, so the timestamp rules a prompt without `<|notimestamps|>` would turn
    /// on are not applied ([`crate::lid`]).
    pub detect_language: bool,
}

/// The decoded window.
#[derive(Debug, Clone, PartialEq)]
pub struct WindowResult {
    /// Hypotheses, best first.
    pub hypotheses: Vec<Hypothesis>,
    /// Probability of `<|nospeech|>` at the `<|startoftranscript|>` position.
    pub no_speech_prob: f32,
}

/// Where the prompt's parts are.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PromptLayout {
    /// Index of `<|startoftranscript|>`.
    pub sot_index: usize,
    /// Whether timestamp tokens are generated.
    pub timestamps: bool,
}

/// Reads the prompt as CTranslate2's `get_sot_index` and `get_prompt_length` do.
///
/// # Errors
///
/// [`DecodeError::Invalid`] without `<|startoftranscript|>`; [`DecodeError::Unsupported`] when
/// tokens follow the task tokens (a hard prefix).
pub fn prompt_layout(prompt: &[u32], rules: &LogitRules) -> Result<PromptLayout, DecodeError> {
    let s = rules.special;
    let sot_index = prompt
        .iter()
        .position(|t| *t == s.sot)
        .ok_or(DecodeError::Invalid(
            "the prompt has no <|startoftranscript|>",
        ))?;
    let task_end = sot_index
        + prompt[sot_index..]
            .iter()
            .take_while(|t| (s.sot..=s.no_timestamps).contains(*t))
            .count();
    if task_end != prompt.len() {
        return Err(DecodeError::Unsupported(
            "prefix: tokens after the task tokens form a hard prefix",
        ));
    }
    Ok(PromptLayout {
        sot_index,
        timestamps: prompt.last() != Some(&s.no_timestamps),
    })
}

/// A window's search, validated and resolved from its prompt: what both the host reference
/// ([`decode_window`]) and the decode lane run.
#[derive(Debug, Clone, PartialEq)]
pub struct WindowPlan {
    /// The rules, with timestamp mode set from the prompt.
    pub rules: LogitRules,
    /// Where the prompt's parts are.
    pub layout: PromptLayout,
    /// Decoding steps allowed, end token included.
    pub step_limit: usize,
    /// How the window's rows choose tokens.
    pub mode: Mode,
    /// Length penalty as CTranslate2 receives it.
    pub length_penalty: f32,
}

/// How a window's rows choose their tokens.
#[derive(Debug, Clone, PartialEq)]
pub enum Mode {
    /// Beam search over more than one beam.
    Beam(BeamParams),
    /// Independent rows: one greedy row, or `best_of` sampled rows. Every row is returned.
    Rows(Vec<Choice>),
}

impl Mode {
    /// Rows the window occupies.
    #[must_use]
    pub fn rows(&self) -> usize {
        match self {
            Self::Beam(params) => params.width,
            Self::Rows(choices) => choices.len(),
        }
    }
}

/// Validates `search` for `prompt` and resolves everything a window's search needs.
///
/// # Errors
///
/// The prompt errors of [`prompt_layout`] and [`step_limit`], and [`DecodeError::Invalid`] for
/// a beam wider than half the vocabulary, a `num_hypotheses` outside
/// `1..=round(beam_size * patience)`, or no sampled row.
pub fn plan_window(prompt: &[u32], search: &WindowSearch) -> Result<WindowPlan, DecodeError> {
    let mut rules = search.rules.clone();
    let mut layout = prompt_layout(prompt, &rules)?;
    layout.timestamps &= !search.detect_language;
    rules.timestamps = layout
        .timestamps
        .then_some(search.max_initial_timestamp_index);
    let limit = step_limit(prompt.len(), search.max_new_tokens)?;
    let mode = match search.strategy {
        Strategy::Beam { width, patience } if width > 1 => {
            if 2 * width > rules.special.vocab_size() {
                return Err(DecodeError::Invalid(
                    "the beam is wider than half the vocabulary",
                ));
            }
            let max_candidates = BeamParams::max_candidates(width, patience);
            if search.num_hypotheses == 0 || search.num_hypotheses > max_candidates {
                return Err(DecodeError::Invalid(
                    "num_hypotheses must be in 1..=round(beam_size * patience)",
                ));
            }
            Mode::Beam(BeamParams {
                width,
                max_candidates,
                length_penalty: search.length_penalty,
                num_hypotheses: search.num_hypotheses,
                step_limit: limit,
                eot: rules.special.eot,
                arithmetic: rules.arithmetic,
            })
        }
        Strategy::Beam { .. } => Mode::Rows(vec![Choice::Best]),
        Strategy::Sample {
            temperature,
            best_of,
            seed,
            window,
        } => {
            if best_of == 0 {
                return Err(DecodeError::Invalid("best_of must be at least 1"));
            }
            Mode::Rows(
                (0..best_of)
                    .map(|row| Choice::Sample {
                        temperature,
                        key: SampleKey {
                            seed,
                            window,
                            row: u32::try_from(row).unwrap_or(u32::MAX),
                        },
                    })
                    .collect(),
            )
        }
    };
    Ok(WindowPlan {
        rules,
        layout,
        step_limit: limit,
        mode,
        length_penalty: search.length_penalty,
    })
}

/// Decodes one window.
///
/// # Errors
///
/// The errors of [`plan_window`].
pub fn decode_window(
    source: &mut impl LogitSource,
    prompt: &[u32],
    search: &WindowSearch,
) -> Result<WindowResult, DecodeError> {
    let plan = plan_window(prompt, search)?;
    let no_speech_prob = plan
        .rules
        .no_speech_prob(&source.logits(&prompt[..=plan.layout.sot_index]));
    let hypotheses = match &plan.mode {
        Mode::Beam(params) => beam_window(source, prompt, &plan.rules, *params),
        Mode::Rows(choices) => {
            let rows = rows_window(source, prompt, &plan.rules, choices, plan.step_limit);
            let count = rows.len();
            finalize(
                rows.into_iter().map(|row| (row.tokens, row.score)),
                plan.length_penalty,
                count,
            )
        }
    };
    Ok(WindowResult {
        hypotheses,
        no_speech_prob,
    })
}

fn processed_log_probs(
    source: &mut impl LogitSource,
    prompt: &[u32],
    generated: &[u32],
    rules: &LogitRules,
) -> Vec<f32> {
    let tokens: Vec<u32> = prompt.iter().chain(generated).copied().collect();
    rules.log_probs(generated, source.logits(&tokens))
}

fn beam_window(
    source: &mut impl LogitSource,
    prompt: &[u32],
    rules: &LogitRules,
    params: BeamParams,
) -> Vec<Hypothesis> {
    let mut group = BeamGroup::new(params);
    loop {
        let log_probs: Vec<Vec<f32>> = group
            .alive()
            .iter()
            .map(|beam| processed_log_probs(source, prompt, &beam.tokens, rules))
            .collect();
        if group.advance(&log_probs) {
            return group
                .result()
                .map(<[Hypothesis]>::to_vec)
                .unwrap_or_default();
        }
    }
}

fn rows_window(
    source: &mut impl LogitSource,
    prompt: &[u32],
    rules: &LogitRules,
    choices: &[Choice],
    limit: usize,
) -> Vec<Row> {
    choices
        .iter()
        .map(|choice| {
            let mut row = Row::new(*choice, rules.special.eot, limit, rules.arithmetic);
            // The row's tokens are what CTranslate2's `alive_seq` holds while it is alive.
            while !row.finished {
                row.advance(&processed_log_probs(source, prompt, &row.tokens, rules));
            }
            row
        })
        .collect()
}
