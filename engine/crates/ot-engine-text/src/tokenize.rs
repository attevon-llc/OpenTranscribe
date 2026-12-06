//! Tokenization with the pinned `tokenizers` crate, as Python's fast tokenizers do it.
//!
//! The backends call [`TextTokenizer`] the way the Python app calls `transformers`:
//! `tokenizer(texts, padding=True, truncation=True, max_length=N)` for single texts and
//! `tokenizer(queries, passages, ...)` for cross-encoder pairs (`truncation=True` is
//! `longest_first`). `transformers` turns off the truncation and padding a `tokenizer.json`
//! carries and sets them per call; so does this type, from [`TokenizerOptions`]. Offsets are
//! code points (`encode_batch_char_offsets`), which is what Python's `offset_mapping` holds.
//!
//! Docs: <https://docs.rs/tokenizers/0.23.2/tokenizers/tokenizer/struct.Tokenizer.html>
//! (`from_file`, `with_truncation`, `with_padding`, `encode_batch_char_offsets`),
//! <https://docs.rs/tokenizers/0.23.2/tokenizers/utils/truncation/struct.TruncationParams.html>,
//! <https://docs.rs/tokenizers/0.23.2/tokenizers/utils/padding/struct.PaddingParams.html>.

use std::path::Path;

use tokenizers::{
    EncodeInput, Encoding, PaddingParams, PaddingStrategy, Tokenizer, TruncationParams,
    TruncationStrategy,
};

/// A tokenizer that cannot be loaded or used.
#[derive(Debug, thiserror::Error)]
pub enum TokenizeError {
    /// `tokenizer.json` could not be read or parsed.
    #[error("cannot load {path}: {reason}")]
    Load {
        /// The file.
        path: String,
        /// The crate's message.
        reason: String,
    },
    /// The pad token is not in the vocabulary.
    #[error("the pad token {0:?} is not in the vocabulary")]
    PadToken(String),
    /// The settings were refused (a pair longer than the special tokens allow, ...).
    #[error("tokenizer settings refused: {0}")]
    Settings(String),
    /// Encoding failed.
    #[error("encoding failed: {0}")]
    Encode(String),
}

/// What each call does, as the Python call's arguments.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TokenizerOptions {
    /// `max_length`: tokens per sequence (or pair) including the special tokens.
    pub max_length: usize,
    /// `pad_token` (`tokenizer_config.json`), used when `tokenizer.json` has no padding entry.
    pub pad_token: String,
}

/// One input after tokenization; every vector has the batch's padded length.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Encoded {
    /// Token ids.
    pub ids: Vec<u32>,
    /// 1 for a real token, 0 for padding.
    pub attention_mask: Vec<u32>,
    /// Segment ids (0 for the first sequence, 1 for the second of a pair).
    pub type_ids: Vec<u32>,
    /// `(start, end)` of each token in its own sequence, in code points; `(0, 0)` for special
    /// and padding tokens.
    pub offsets: Vec<(usize, usize)>,
}

impl From<Encoding> for Encoded {
    fn from(e: Encoding) -> Self {
        Self {
            ids: e.get_ids().to_vec(),
            attention_mask: e.get_attention_mask().to_vec(),
            type_ids: e.get_type_ids().to_vec(),
            offsets: e.get_offsets().to_vec(),
        }
    }
}

/// A model's `tokenizer.json` with per-call truncation and batch padding.
#[derive(Debug)]
pub struct TextTokenizer {
    inner: Tokenizer,
}

impl TextTokenizer {
    /// Loads `tokenizer.json`, truncating to `options.max_length` (longest first, as
    /// `truncation=True`) and padding each batch to its longest input (`padding=True`).
    ///
    /// # Errors
    ///
    /// [`TokenizeError`] when the file cannot be loaded, the pad token is unknown or the
    /// truncation is refused.
    pub fn from_file(path: &Path, options: &TokenizerOptions) -> Result<Self, TokenizeError> {
        let mut inner = Tokenizer::from_file(path).map_err(|e| TokenizeError::Load {
            path: path.display().to_string(),
            reason: e.to_string(),
        })?;
        let padding = match inner.get_padding() {
            Some(p) => PaddingParams {
                strategy: PaddingStrategy::BatchLongest,
                pad_to_multiple_of: None,
                ..p.clone()
            },
            None => {
                let id = inner
                    .token_to_id(&options.pad_token)
                    .ok_or_else(|| TokenizeError::PadToken(options.pad_token.clone()))?;
                PaddingParams {
                    strategy: PaddingStrategy::BatchLongest,
                    pad_id: id,
                    pad_token: options.pad_token.clone(),
                    ..PaddingParams::default()
                }
            }
        };
        inner
            .with_truncation(Some(TruncationParams {
                max_length: options.max_length,
                strategy: TruncationStrategy::LongestFirst,
                ..TruncationParams::default()
            }))
            .map_err(|e| TokenizeError::Settings(e.to_string()))?;
        inner.with_padding(Some(padding));
        Ok(Self { inner })
    }

    fn batch(&self, inputs: Vec<EncodeInput<'_>>) -> Result<Vec<Encoded>, TokenizeError> {
        self.inner
            .encode_batch_char_offsets(inputs, true)
            .map(|v| v.into_iter().map(Encoded::from).collect())
            .map_err(|e| TokenizeError::Encode(e.to_string()))
    }

    /// Tokenizes single texts as one padded batch.
    ///
    /// # Errors
    ///
    /// [`TokenizeError::Encode`].
    pub fn encode_batch(&self, texts: &[String]) -> Result<Vec<Encoded>, TokenizeError> {
        self.batch(texts.iter().map(|t| t.as_str().into()).collect())
    }

    /// Tokenizes `(query, passage)` pairs as one padded batch, with the model's pair template.
    ///
    /// # Errors
    ///
    /// [`TokenizeError::Encode`].
    pub fn encode_pairs(
        &self,
        query: &str,
        passages: &[String],
    ) -> Result<Vec<Encoded>, TokenizeError> {
        self.batch(
            passages
                .iter()
                .map(|p| (query, p.as_str()).into())
                .collect(),
        )
    }
}
