//! GLiNER-PII's `predict_entities` on the native span model: gliner 0.2.30's text side around
//! `ot-encoder`'s [`SpanBackend`], as a [`SpanNer`] (`Text.Ner`, and Presidio's GLiNER model
//! for `DetectPii`'s `use_ner` through [`crate::native::pii`]).
//!
//! Per text, as `GLiNER.inference` does it for one text (`model.py`,
//! `data_processing/processor.py`, `decoding/decoder.py`):
//!
//! 1. `_filter_valid_texts`: a text with no word (`text.strip()` empty) has no entity;
//! 2. the whitespace word splitter (`ot_pii::gliner::words`), code-point offsets;
//! 3. the labels de-duplicated in order (`_normalize_label_set`: `dict.fromkeys`), and the
//!    prompt `[<<ENT>>, label]…, <<SEP>>` (an empty label adds its `<<ENT>>` only), then the
//!    words, tokenized as pre-split words (`is_split_into_words=True`) with the special tokens,
//!    no truncation (the tokenizer's `model_max_length` is unbounded) and no padding;
//! 4. each text word's first sub-token (`prepare_word_mask`, `subtoken_pooling = first`);
//! 5. the span probabilities ([`SpanBackend::scores`]), then the decoder
//!    (`ot_pii::gliner::decode`) and the word spans mapped back to code points.
//!
//! Texts are run as one batch ([`GlinerModel::predict_batch`]); each row's scores do not
//! depend on the others (every attention, LSTM step and gather is masked to its own row).

use std::borrow::Cow;
use std::path::{Path, PathBuf};

use ot_encoder::manifest::Manifest;
use ot_encoder::span::{SpanBackend, SpanBatch, SpanScores, span_head};
use ot_engine_core::{Class, EngineError};
use ot_pii::gliner::decode::{SpanProbs, decode};
use ot_pii::gliner::words::{Word, WordSplitter};
use ot_pii::{Error as PiiError, SpanOptions, SpanPrediction};
use serde::Deserialize;
use tokenizers::normalizers::replace::ReplacePattern;
use tokenizers::normalizers::{NFC, Replace, Sequence, Strip};
use tokenizers::{EncodeInput, InputSequence, NormalizerWrapper, Tokenizer};

use crate::backend::{ModelInfo, NerOptions, SpanNer, TextSpan};
use crate::native::spacy::span_u32;

/// A GLiNER model that could not be loaded or run.
#[derive(Debug, thiserror::Error)]
pub enum GlinerError {
    /// A file of the snapshot could not be read or parsed.
    #[error("{path}: {reason}")]
    File {
        /// The file.
        path: PathBuf,
        /// Why.
        reason: String,
    },
    /// The snapshot is not the GLiNER variant this runs.
    #[error("unsupported GLiNER snapshot: {0}")]
    Unsupported(String),
    /// Tokenization failed.
    #[error("tokenizing: {0}")]
    Tokenize(String),
    /// The span model failed.
    #[error("span model: {0}")]
    Model(#[from] ot_encoder::EncoderError),
    /// The engine's runner refused or failed the call (queue full, model not loadable).
    #[error("span model runner: {0}")]
    Engine(EngineError),
    /// The word splitter's tables did not load.
    #[error("word splitter: {0}")]
    Words(#[from] PiiError),
}

/// `gliner_config.json`: what the text side reads.
#[derive(Deserialize)]
struct Config {
    ent_token: String,
    sep_token: String,
    #[serde(default = "whitespace")]
    words_splitter_type: String,
}

fn whitespace() -> String {
    "whitespace".to_owned()
}

/// One text ready for the model.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EncodedText {
    /// The prompt's and the text's token ids, with the special tokens.
    pub ids: Vec<u32>,
    /// The token index of each word's first sub-token (`None`: the word has no token).
    pub starts: Vec<Option<usize>>,
    /// The words, code points of the text.
    pub words: Vec<Word>,
}

/// What [`GlinerModel`] runs its rows on: a [`SpanBackend`] called directly, or the engine's
/// span model (`crate::native::span::SpanModel`: registered once per card, leased, batched
/// with other calls in the call's admission class).
pub trait SpanRunner: Send + Sync {
    /// The span model's manifest.
    fn manifest(&self) -> &Manifest;

    /// The span probabilities of every row of `batch`, run in `class`.
    ///
    /// # Errors
    ///
    /// The status the caller should see.
    fn scores(&self, class: Class, batch: SpanBatch) -> Result<Vec<SpanScores>, EngineError>;
}

/// A [`SpanBackend`] called on the caller's thread (tests, the parity legs).
struct Direct(Box<dyn SpanBackend>);

impl SpanRunner for Direct {
    fn manifest(&self) -> &Manifest {
        self.0.manifest()
    }

    fn scores(&self, _class: Class, batch: SpanBatch) -> Result<Vec<SpanScores>, EngineError> {
        self.0
            .scores(&batch)
            .map_err(|e| EngineError::Internal(format!("GLiNER span model: {e}")))
    }
}

/// GLiNER-PII: its tokenizer, word splitter and prompt tokens around a span backend.
pub struct GlinerModel {
    info: ModelInfo,
    tokenizer: Tokenizer,
    splitter: WordSplitter,
    ent_token: String,
    sep_token: String,
    pad_id: u32,
    max_width: usize,
    backend: Box<dyn SpanRunner>,
}

impl std::fmt::Debug for GlinerModel {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("GlinerModel")
            .field("info", &self.info)
            .field("ent_token", &self.ent_token)
            .field("sep_token", &self.sep_token)
            .field("max_width", &self.max_width)
            .finish_non_exhaustive()
    }
}

/// The normalizer transformers 5.10.4's `DebertaV2Tokenizer.__init__` gives the tokenizer it
/// loads (`tokenization_deberta_v2.py`, `do_lower_case = false` as GLiNER-PII's
/// `tokenizer_config.json` says): runs of whitespace and each tab or newline to one space,
/// NFC, trailing whitespace stripped. It replaces the `tokenizer.json`'s own normalizer (the
/// SentencePiece charsmap, which folds `…` into `...`), so v0.7.0 never ran that one; the
/// model, pre-tokenizer and template of the file are what transformers keeps.
fn deberta_v2_normalizer() -> Result<NormalizerWrapper, GlinerError> {
    let whitespace = Replace::new(ReplacePattern::Regex(r"\s{2,}|[\n\r\t]".into()), " ")
        .map_err(|e| GlinerError::Tokenize(e.to_string()))?;
    Ok(NormalizerWrapper::Sequence(Sequence::new(vec![
        NormalizerWrapper::Replace(whitespace),
        NormalizerWrapper::NFC(NFC),
        NormalizerWrapper::StripNormalizer(Strip::new(false, true)),
    ])))
}

fn file_error(path: &Path, reason: impl std::fmt::Display) -> GlinerError {
    GlinerError::File {
        path: path.to_path_buf(),
        reason: reason.to_string(),
    }
}

impl GlinerModel {
    /// The text side of the snapshot in `dir` (`gliner_config.json`, `tokenizer.json`) around
    /// `backend`, which must run the same snapshot's span model; `info` is what replies report.
    ///
    /// # Errors
    ///
    /// [`GlinerError::File`] for a file that cannot be read; [`GlinerError::Unsupported`] for
    /// another word splitter, or prompt tokens the tokenizer does not know or that differ from
    /// the backend's class token.
    pub fn new(
        dir: &Path,
        info: ModelInfo,
        backend: Box<dyn SpanBackend>,
    ) -> Result<Self, GlinerError> {
        Self::on(dir, info, Box::new(Direct(backend)))
    }

    /// [`Self::new`] around any [`SpanRunner`]: the engine's batching span model.
    ///
    /// # Errors
    ///
    /// As [`Self::new`].
    pub fn on(
        dir: &Path,
        info: ModelInfo,
        backend: Box<dyn SpanRunner>,
    ) -> Result<Self, GlinerError> {
        let config_path = dir.join("gliner_config.json");
        let text =
            std::fs::read_to_string(&config_path).map_err(|e| file_error(&config_path, e))?;
        let config: Config =
            serde_json::from_str(&text).map_err(|e| file_error(&config_path, e))?;
        if config.words_splitter_type != "whitespace" {
            return Err(GlinerError::Unsupported(format!(
                "words_splitter_type `{}`",
                config.words_splitter_type
            )));
        }
        let tokenizer_path = dir.join("tokenizer.json");
        let mut tokenizer =
            Tokenizer::from_file(&tokenizer_path).map_err(|e| file_error(&tokenizer_path, e))?;
        // transformers sets truncation and padding per call; GLiNER asks for none here (one
        // text per row, `model_max_length` unbounded).
        tokenizer
            .with_truncation(None)
            .map_err(|e| GlinerError::Tokenize(e.to_string()))?;
        tokenizer.with_padding(None);
        tokenizer
            .with_normalizer(Some(deberta_v2_normalizer()?))
            .map_err(|e| GlinerError::Tokenize(e.to_string()))?;
        let (max_width, class_token) = span_head(backend.manifest())?;
        if tokenizer.token_to_id(&config.ent_token) != Some(class_token)
            || tokenizer.token_to_id(&config.sep_token).is_none()
        {
            return Err(GlinerError::Unsupported(format!(
                "prompt tokens {} / {} against class token {class_token}",
                config.ent_token, config.sep_token
            )));
        }
        Ok(Self {
            info,
            tokenizer,
            splitter: WordSplitter::new()?,
            ent_token: config.ent_token,
            sep_token: config.sep_token,
            pad_id: backend.manifest().dims.pad_token_id,
            max_width,
            backend,
        })
    }

    /// The labels de-duplicated in order (`dict.fromkeys`).
    fn unique(labels: &[String]) -> Vec<&str> {
        let mut unique: Vec<&str> = Vec::with_capacity(labels.len());
        for label in labels {
            if !unique.contains(&label.as_str()) {
                unique.push(label);
            }
        }
        unique
    }

    /// `text` with the prompt of `labels`, as the model takes it, or `None` for a text with no
    /// word (GLiNER returns no entity for it).
    ///
    /// # Errors
    ///
    /// [`GlinerError::Tokenize`].
    pub fn encode(
        &self,
        text: &str,
        labels: &[String],
    ) -> Result<Option<EncodedText>, GlinerError> {
        let unique = Self::unique(labels);
        self.prepare(text, &self.prompt(&unique))
    }

    /// The prompt words of `labels` (already de-duplicated).
    fn prompt<'l>(&'l self, labels: &'l [&'l str]) -> Vec<&'l str> {
        let mut out = Vec::with_capacity(2 * labels.len() + 1);
        for label in labels {
            out.push(self.ent_token.as_str());
            if !label.is_empty() {
                out.push(*label);
            }
        }
        out.push(self.sep_token.as_str());
        out
    }

    /// The token ids and word starts of `text` after `prompt`, or `None` for a text with no
    /// word.
    fn prepare(&self, text: &str, prompt: &[&str]) -> Result<Option<EncodedText>, GlinerError> {
        let chars: Vec<char> = text.chars().collect();
        let words = self.splitter.split(&chars);
        if words.is_empty() {
            return Ok(None);
        }
        let strings: Vec<String> = words
            .iter()
            .map(|w| {
                chars
                    .get(w.start..w.end)
                    .unwrap_or_default()
                    .iter()
                    .collect()
            })
            .collect();
        let mut pieces: Vec<&str> = prompt.to_vec();
        pieces.extend(strings.iter().map(String::as_str));
        let input = EncodeInput::Single(InputSequence::PreTokenized(Cow::Owned(pieces)));
        let encoding = self
            .tokenizer
            .encode(input, true)
            .map_err(|e| GlinerError::Tokenize(e.to_string()))?;
        let mut starts = vec![None; words.len()];
        let mut previous = None;
        for (t, word) in encoding.get_word_ids().iter().enumerate() {
            if let Some(w) = *word {
                let w = w as usize;
                if previous != Some(w)
                    && let Some(slot) = w.checked_sub(prompt.len()).and_then(|i| starts.get_mut(i))
                {
                    *slot = Some(t);
                }
            }
            previous = word.map(|w| w as usize);
        }
        Ok(Some(EncodedText {
            ids: encoding.get_ids().to_vec(),
            starts,
            words,
        }))
    }

    /// `predict_entities` for every text of `texts` with the same labels and options, in one
    /// batch through the backend, in admission class `class`.
    ///
    /// # Errors
    ///
    /// [`GlinerError::Tokenize`], [`GlinerError::Model`] or the runner's
    /// [`GlinerError::Engine`]; a row whose label count is not the prompt's is a
    /// [`GlinerError::Unsupported`].
    pub fn predict_batch(
        &self,
        class: Class,
        texts: &[&str],
        labels: &[String],
        options: &SpanOptions,
    ) -> Result<Vec<Vec<SpanPrediction>>, GlinerError> {
        let unique = Self::unique(labels);
        let prompt = self.prompt(&unique);
        let prepared = texts
            .iter()
            .map(|t| self.prepare(t, &prompt))
            .collect::<Result<Vec<_>, _>>()?;
        let rows: Vec<(Vec<u32>, Vec<Option<usize>>)> = prepared
            .iter()
            .flatten()
            .map(|p| (p.ids.clone(), p.starts.clone()))
            .collect();
        let mut scores = if rows.is_empty() {
            Vec::new()
        } else {
            self.backend
                .scores(class, SpanBatch::new(rows, self.pad_id)?)
                .map_err(GlinerError::Engine)?
        }
        .into_iter();
        let mut out = Vec::with_capacity(texts.len());
        for p in &prepared {
            let Some(p) = p else {
                out.push(Vec::new());
                continue;
            };
            let s = scores
                .next()
                .ok_or_else(|| GlinerError::Unsupported("the backend dropped a row".into()))?;
            if s.classes != unique.len() || s.words != p.words.len() {
                return Err(GlinerError::Unsupported(format!(
                    "{} labels and {} words scored for a prompt of {} and a text of {}",
                    s.classes,
                    s.words,
                    unique.len(),
                    p.words.len()
                )));
            }
            let spans = decode(
                SpanProbs {
                    probs: &s.probs,
                    words: s.words,
                    max_width: self.max_width,
                    classes: s.classes,
                },
                options,
            );
            out.push(
                spans
                    .into_iter()
                    .filter_map(|span| {
                        let (first, last) = (p.words.get(span.start)?, p.words.get(span.end)?);
                        Some(SpanPrediction {
                            label: (*unique.get(span.class)?).to_owned(),
                            start: first.start,
                            end: last.end,
                            score: f64::from(span.score),
                        })
                    })
                    .collect(),
            );
        }
        Ok(out)
    }
}

impl SpanNer for GlinerModel {
    fn model(&self) -> &ModelInfo {
        &self.info
    }

    /// One batch for all of `texts`, queued in `class` on the engine's span model (the class
    /// orders the call, it does not change the result).
    fn ner(
        &self,
        class: Class,
        texts: &[String],
        options: &NerOptions,
    ) -> Result<Vec<Vec<TextSpan>>, EngineError> {
        let span_options = SpanOptions {
            flat_ner: options.flat_ner,
            threshold: options.threshold,
            multi_label: options.multi_label,
        };
        let texts: Vec<&str> = texts.iter().map(String::as_str).collect();
        self.predict_batch(class, &texts, &options.labels, &span_options)
            .map_err(|e| match e {
                GlinerError::Engine(e) => e,
                other => EngineError::Internal(format!("GLiNER: {other}")),
            })?
            .into_iter()
            .map(|spans| {
                spans
                    .into_iter()
                    .map(|p| {
                        Ok(TextSpan {
                            start: span_u32(p.start)?,
                            end: span_u32(p.end)?,
                            entity: p.label,
                            score: p.score,
                            recognizer: self.info.id.clone(),
                        })
                    })
                    .collect()
            })
            .collect()
    }
}
