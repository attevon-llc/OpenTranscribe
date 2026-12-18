//! The recorded CTranslate2 4.8.4 search runs (`tests/fixtures/ct2_search.json`, from
//! `scripts/bench/wn_oracle/search_semantics_ct2.py`): what the search kernels' leg replays on the
//! device and `tests/wsearch_logic.rs` replays through the kernels' logic on a CPU.
//!
//! Each model's logits depend only on the last input token, so they are a table and both sides
//! are fed CTranslate2's own values.

use std::collections::BTreeMap;
use std::path::Path;

use serde::Deserialize;

use super::LegError;
use crate::reference::search::{Arithmetic, LogitRules, LogitSource, Strategy, WindowSearch};
use crate::vocab::SpecialTokens;

/// The recorded runs.
#[derive(Debug, Deserialize)]
pub struct Goldens {
    special: Special,
    suppress_ids: Vec<u32>,
    suppress_ids_begin: Vec<u32>,
    models: BTreeMap<String, Model>,
}

#[derive(Debug, Deserialize)]
struct Special {
    eot: u32,
    sot: u32,
    no_speech: u32,
    no_timestamps: u32,
    vocab_size: u32,
}

#[derive(Debug, Deserialize)]
struct Model {
    logits: Vec<String>,
    cases: Vec<Case>,
    sampled: Vec<Case>,
}

/// One `generate` call and what CTranslate2 returned.
#[derive(Debug, Clone, Deserialize)]
pub struct Case {
    /// Prompt ids.
    pub prompt: Vec<u32>,
    /// The options it ran with.
    pub options: Options,
    /// Returned token sequences, best first.
    pub sequences: Vec<Vec<u32>>,
    /// Their final scores.
    pub scores: Vec<f32>,
    /// Probability of `<|nospeech|>` at `<|startoftranscript|>`.
    pub no_speech_prob: f32,
}

/// The options of a case, with CTranslate2's defaults.
#[derive(Debug, Clone, Deserialize)]
pub struct Options {
    /// Beam width; 1 is greedy (or sampling, with a temperature).
    pub beam_size: usize,
    /// Total length limit, prompt included.
    pub max_length: u32,
    /// Length penalty.
    #[serde(default = "one")]
    pub length_penalty: f32,
    /// Patience.
    #[serde(default = "one")]
    pub patience: f32,
    /// Repetition penalty.
    #[serde(default = "one")]
    pub repetition_penalty: f32,
    /// n-gram size that may not repeat.
    #[serde(default)]
    pub no_repeat_ngram_size: usize,
    /// Blank suppression at the first step.
    #[serde(default = "yes")]
    pub suppress_blank: bool,
    /// Suppressed ids; `-1` is the model's list.
    #[serde(default = "default_suppress")]
    pub suppress_tokens: Vec<i64>,
    /// Max initial timestamp index.
    #[serde(default = "fifty")]
    pub max_initial_timestamp_index: u32,
    /// Hypotheses returned.
    #[serde(default = "one_usize")]
    pub num_hypotheses: usize,
    /// Sampling temperature of a sampled case.
    #[serde(default)]
    pub sampling_temperature: Option<f32>,
}

fn one() -> f32 {
    1.0
}
fn one_usize() -> usize {
    1
}
fn yes() -> bool {
    true
}
fn fifty() -> u32 {
    50
}
fn default_suppress() -> Vec<i64> {
    vec![-1]
}

/// A model's logits table: row `x` is what follows input token `x`.
#[derive(Debug, Clone)]
pub struct Table(Vec<Vec<f32>>);

impl Table {
    /// The logits after input token `token`; empty for an unknown token, which fails any
    /// comparison loudly.
    #[must_use]
    pub fn row(&self, token: u32) -> &[f32] {
        self.0.get(token as usize).map_or(&[], Vec::as_slice)
    }
}

impl LogitSource for Table {
    fn logits(&mut self, tokens: &[u32]) -> Vec<f32> {
        tokens
            .last()
            .map(|t| self.row(*t).to_vec())
            .unwrap_or_default()
    }
}

impl Goldens {
    /// Reads the fixture.
    ///
    /// # Errors
    ///
    /// [`LegError::Oracle`] when the file is missing or malformed.
    pub fn load(path: &Path) -> Result<Self, LegError> {
        let oracle = |reason: String| LegError::Oracle {
            path: path.to_path_buf(),
            reason,
        };
        let text = std::fs::read_to_string(path).map_err(|e| oracle(e.to_string()))?;
        serde_json::from_str(&text).map_err(|e| oracle(e.to_string()))
    }

    /// The special token layout.
    ///
    /// # Errors
    ///
    /// [`LegError::Oracle`] when the recorded ids are not in Whisper's order.
    pub(crate) fn special(&self) -> Result<SpecialTokens, LegError> {
        let s = &self.special;
        SpecialTokens::new(s.eot, s.sot, s.no_speech, s.no_timestamps, s.vocab_size).map_err(|e| {
            LegError::Oracle {
                path: "ct2_search.json".into(),
                reason: e.to_string(),
            }
        })
    }

    /// Every deterministic case with its model's name.
    pub fn cases(&self) -> impl Iterator<Item = (&str, &Case)> {
        self.models
            .iter()
            .flat_map(|(name, m)| m.cases.iter().map(move |c| (name.as_str(), c)))
    }

    /// Every sampled case with its model's name.
    pub(crate) fn sampled(&self) -> impl Iterator<Item = (&str, &Case)> {
        self.models
            .iter()
            .flat_map(|(name, m)| m.sampled.iter().map(move |c| (name.as_str(), c)))
    }

    /// The model's logits table; empty for an unknown model.
    #[must_use]
    pub fn source(&self, model: &str) -> Table {
        let rows = self.models.get(model).map_or_else(Vec::new, |m| {
            m.logits.iter().map(|hex| decode_row(hex)).collect()
        });
        Table(rows)
    }

    /// The rules of `options`; `timestamps` is left for the prompt to decide.
    ///
    /// # Errors
    ///
    /// As `Self::special`.
    pub fn rules(&self, options: &Options, arithmetic: Arithmetic) -> Result<LogitRules, LegError> {
        let mut suppress = Vec::new();
        for id in &options.suppress_tokens {
            match u32::try_from(*id) {
                Ok(id) => suppress.push(id),
                // CTranslate2's `generate` maps -1 to the model's list (`whisper.cc:309-316`).
                Err(_) if *id == -1 => suppress.extend(&self.suppress_ids),
                Err(_) => {}
            }
        }
        Ok(LogitRules {
            special: self.special()?,
            suppress,
            suppress_begin: if options.suppress_blank {
                self.suppress_ids_begin.clone()
            } else {
                Vec::new()
            },
            repetition_penalty: options.repetition_penalty,
            no_repeat_ngram_size: options.no_repeat_ngram_size,
            timestamps: None,
            arithmetic,
        })
    }

    /// A deterministic case as the reference's window search.
    ///
    /// # Errors
    ///
    /// As `Self::special`.
    pub fn search(&self, case: &Case, arithmetic: Arithmetic) -> Result<WindowSearch, LegError> {
        let o = &case.options;
        let prompt = u32::try_from(case.prompt.len()).unwrap_or(u32::MAX);
        Ok(WindowSearch {
            rules: self.rules(o, arithmetic)?,
            strategy: Strategy::Beam {
                width: o.beam_size,
                patience: o.patience,
            },
            length_penalty: o.length_penalty,
            // faster-whisper passes the total length; the reference takes new tokens.
            max_new_tokens: (o.max_length != 448).then(|| o.max_length.saturating_sub(prompt)),
            max_initial_timestamp_index: o.max_initial_timestamp_index,
            num_hypotheses: o.num_hypotheses,
            detect_language: false,
        })
    }
}

/// One row of the table: big-endian hex of little-endian `f32` bits.
fn decode_row(hex: &str) -> Vec<f32> {
    (0..hex.len() / 8)
        .map(|i| {
            let bits = u32::from_str_radix(&hex[8 * i..8 * i + 8], 16).unwrap_or(u32::MAX);
            f32::from_le_bytes(bits.to_be_bytes())
        })
        .collect()
}
