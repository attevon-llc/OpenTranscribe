//! The encoder roles: `Classify`, `Rerank` and `EmbedText` over one `EncoderModel` each.
//!
//! Each call is tokenized on the caller's thread (the blocking pool) the way the Python app
//! calls `transformers` ([`crate::tokenize`]: truncation to the model's row limit, the pair
//! template for a cross-encoder), its rows stripped of the batch padding, and handed to the
//! model's runner, which batches it with other calls of the same length bucket. The model's
//! output rows come back in input order.

use std::path::Path;

use ot_encoder::Output;
use ot_engine_core::{Class, EngineError};

use super::encoder::EncoderModel;
use crate::backend::{
    Classifier, Embedder, EmbedderInfo, Embeddings, LabelScores, ModelInfo, Reranker,
};
use crate::tokenize::{Encoded, TextTokenizer, TokenizeError, TokenizerOptions};

/// The model's tokenizer, truncating to its row limit.
fn tokenizer(dir: &Path, model: &EncoderModel) -> Result<TextTokenizer, TokenizeError> {
    let options = TokenizerOptions {
        max_length: model.manifest().max_seq_length,
        pad_token: pad_token(dir),
    };
    TextTokenizer::from_file(&dir.join("tokenizer.json"), &options)
}

/// `pad_token` of `tokenizer_config.json` (a string or an `AddedToken` object); `[PAD]` when
/// the file does not name one. Only used when `tokenizer.json` has no padding entry.
fn pad_token(dir: &Path) -> String {
    let read = || -> Option<String> {
        let text = std::fs::read_to_string(dir.join("tokenizer_config.json")).ok()?;
        let v: serde_json::Value = serde_json::from_str(&text).ok()?;
        match v.get("pad_token")? {
            serde_json::Value::String(s) => Some(s.clone()),
            other => other.get("content")?.as_str().map(str::to_owned),
        }
    };
    read().unwrap_or_else(|| "[PAD]".to_owned())
}

fn internal(e: impl std::fmt::Display) -> EngineError {
    EngineError::Internal(e.to_string())
}

/// One encoder with its tokenizer: the shared part of the three roles.
pub(crate) struct EncoderRole {
    model: EncoderModel,
    tokenizer: TextTokenizer,
    embedder: EmbedderInfo,
}

impl std::fmt::Debug for EncoderRole {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EncoderRole")
            .field("model", &self.model)
            .finish_non_exhaustive()
    }
}

impl EncoderRole {
    /// `model` with the tokenizer of its set directory `dir`; `dtype` is the weights' element
    /// type as `GET /info` reports it.
    ///
    /// # Errors
    ///
    /// [`TokenizeError`] when `tokenizer.json` cannot be loaded.
    pub(crate) fn new(model: EncoderModel, dir: &Path, dtype: &str) -> Result<Self, TokenizeError> {
        let tokenizer = tokenizer(dir, &model)?;
        let m = model.manifest();
        let embedder = EmbedderInfo {
            dimension: m.head.output_width(m.dims.hidden_size),
            max_input_tokens: m.max_seq_length,
            dtype: dtype.to_owned(),
        };
        Ok(Self {
            model,
            tokenizer,
            embedder,
        })
    }

    /// The rows of a tokenized batch without padding, and their token types when the family
    /// has them.
    fn rows(&self, encoded: Vec<Encoded>) -> Rows {
        let typed = self.model.manifest().family.has_token_types();
        let mut out = Rows {
            ids: Vec::with_capacity(encoded.len()),
            types: Vec::with_capacity(encoded.len()),
            tokens: 0,
        };
        for e in encoded {
            let len = e.attention_mask.iter().filter(|&&m| m == 1).count();
            out.tokens += len;
            out.ids.push(e.ids[..len].to_vec());
            out.types.push(e.type_ids[..len].to_vec());
        }
        if !typed {
            out.types.clear();
        }
        out
    }

    fn run(&self, class: Class, encoded: Vec<Encoded>) -> Result<(Output, usize), EngineError> {
        let rows = self.rows(encoded);
        let types = (!rows.types.is_empty()).then_some(rows.types);
        Ok((self.model.run(class, rows.ids, types)?, rows.tokens))
    }
}

/// One call's rows: ids and token types without the batch padding, and the tokens they hold.
struct Rows {
    ids: Vec<Vec<u32>>,
    types: Vec<Vec<u32>>,
    tokens: usize,
}

/// Row `r` of `[rows][width]` values.
fn row(values: &[f32], r: usize, width: usize) -> &[f32] {
    values.get(r * width..(r + 1) * width).unwrap_or_default()
}

impl Classifier for EncoderRole {
    fn model(&self) -> &ModelInfo {
        self.model.info()
    }

    fn classify(&self, class: Class, texts: &[String]) -> Result<Vec<LabelScores>, EngineError> {
        if texts.is_empty() {
            return Ok(Vec::new());
        }
        let encoded = self.tokenizer.encode_batch(texts).map_err(internal)?;
        let Output::Scores { labels, scores, .. } = self.run(class, encoded)?.0 else {
            return Err(internal("a classifier returned embeddings"));
        };
        Ok((0..texts.len())
            .map(|r| {
                labels
                    .iter()
                    .cloned()
                    .zip(row(&scores, r, labels.len()).iter().map(|&s| f64::from(s)))
                    .collect()
            })
            .collect())
    }
}

impl Reranker for EncoderRole {
    fn model(&self) -> &ModelInfo {
        self.model.info()
    }

    fn rerank(
        &self,
        class: Class,
        query: &str,
        passages: &[String],
    ) -> Result<Vec<f64>, EngineError> {
        if passages.is_empty() {
            return Ok(Vec::new());
        }
        let encoded = self
            .tokenizer
            .encode_pairs(query, passages)
            .map_err(internal)?;
        let Output::Scores { labels, logits, .. } = self.run(class, encoded)?.0 else {
            return Err(internal("a cross-encoder returned embeddings"));
        };
        if labels.len() != 1 {
            return Err(internal(format!(
                "a cross-encoder has one logit per pair, this model {}",
                labels.len()
            )));
        }
        Ok(logits.iter().map(|&l| f64::from(l)).collect())
    }
}

impl Embedder for EncoderRole {
    fn model(&self) -> &ModelInfo {
        self.model.info()
    }

    fn info(&self) -> &EmbedderInfo {
        &self.embedder
    }

    fn embed(&self, class: Class, texts: &[String]) -> Result<Embeddings, EngineError> {
        if texts.is_empty() {
            return Ok(Embeddings {
                vectors: Vec::new(),
                prompt_tokens: 0,
            });
        }
        let encoded = self.tokenizer.encode_batch(texts).map_err(internal)?;
        let (output, tokens) = self.run(class, encoded)?;
        let Output::Embeddings { dim, values } = output else {
            return Err(internal("an embedder returned scores"));
        };
        Ok(Embeddings {
            vectors: (0..texts.len())
                .map(|r| row(&values, r, dim).to_vec())
                .collect(),
            prompt_tokens: tokens as u64,
        })
    }
}
