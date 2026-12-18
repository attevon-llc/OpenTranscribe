//! The model's text side for the native backend: the tokenizer, the decoder prompt and the
//! suppression list, as faster-whisper 1.2.1 builds them (`Tokenizer.sot_sequence`,
//! `WhisperModel.get_prompt`, `get_suppressed_tokens`, `Tokenizer.decode`).
//!
//! The tokenizer is the model's own Hugging Face `tokenizer.json`, read with the `tokenizers`
//! crate (the bench reads it the same way); it encodes hotwords and the initial prompt and
//! decodes text tokens. Token ids of the special tokens and languages come from the exported
//! manifest, never from the tokenizer, so the two cannot disagree silently: [`WhisperText::new`]
//! checks that the tokenizer names every one of them as the manifest does.

use std::path::Path;

use ot_whisper::manifest::Manifest;

use crate::error::AsrError;
use crate::types::Task;
use crate::whisper::{WordSpacing, py_strip};

/// faster-whisper's `max_length // 2`: hotwords and previous text are cut to one token less.
const HALF_CONTEXT: usize = 448 / 2;

/// The tokenizer and the manifest's token facts.
pub struct WhisperText {
    tokenizer: tokenizers::Tokenizer,
    manifest: Manifest,
    spacing: WordSpacing,
}

impl std::fmt::Debug for WhisperText {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("WhisperText").finish_non_exhaustive()
    }
}

/// A window's decoder input: the prompt it decodes with and the start sequence its alignment
/// replays (`sot_sequence`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Prompt {
    /// `[<|startofprev|> hotwords previous]` then the start sequence and `<|notimestamps|>`.
    pub tokens: Vec<u32>,
    /// `<|startoftranscript|>`, the language and the task.
    pub start_sequence: Vec<u32>,
}

fn backend(what: impl std::fmt::Display) -> AsrError {
    AsrError::ModelMissing(what.to_string())
}

impl WhisperText {
    /// Reads `tokenizer_json` and checks it against `manifest`.
    ///
    /// # Errors
    ///
    /// [`AsrError::ModelMissing`] when the file does not load or names a special token or a
    /// language with another id than the manifest.
    pub fn new(tokenizer_json: &Path, manifest: Manifest) -> Result<Self, AsrError> {
        let tokenizer = tokenizers::Tokenizer::from_file(tokenizer_json)
            .map_err(|e| backend(format!("{}: {e}", tokenizer_json.display())))?;
        let t = manifest.tokens;
        let mut named: Vec<(String, u32)> = vec![
            ("<|endoftext|>".into(), t.eot),
            ("<|startoftranscript|>".into(), t.sot),
            ("<|notimestamps|>".into(), t.no_timestamps),
            ("<|transcribe|>".into(), t.transcribe),
            ("<|translate|>".into(), t.translate),
            ("<|startofprev|>".into(), t.sot_prev),
        ];
        named.extend(
            manifest
                .languages
                .iter()
                .map(|(code, id)| (format!("<|{code}|>"), *id)),
        );
        if let Some((token, id)) = named
            .iter()
            .find(|(token, id)| tokenizer.token_to_id(token) != Some(*id))
        {
            return Err(backend(format!(
                "{}: {token} is not id {id} as in the model manifest",
                tokenizer_json.display()
            )));
        }
        let spacing = WordSpacing::of_vocab(tokenizer.get_vocab(false).keys());
        Ok(Self {
            tokenizer,
            manifest,
            spacing,
        })
    }

    /// How the tokenizer writes the space before a word, which the word split follows.
    #[must_use]
    pub fn spacing(&self) -> WordSpacing {
        self.spacing
    }

    /// The model's manifest.
    #[must_use]
    pub fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    /// Whether the model is multilingual (its manifest names languages).
    #[must_use]
    pub(crate) fn multilingual(&self) -> bool {
        !self.manifest.languages.is_empty()
    }

    /// The id of a language token, `None` for a code the model does not know.
    #[must_use]
    pub(crate) fn language_token(&self, code: &str) -> Option<u32> {
        self.manifest.languages.get(code).copied()
    }

    /// `Tokenizer.sot_sequence`: `<|startoftranscript|>`, then for a multilingual model the
    /// language and the task.
    ///
    /// # Errors
    ///
    /// [`AsrError::Unsupported`] for a language the model does not know.
    pub fn start_sequence(&self, language: &str, task: Task) -> Result<Vec<u32>, AsrError> {
        let t = self.manifest.tokens;
        if !self.multilingual() {
            return Ok(vec![t.sot]);
        }
        let lang = self
            .language_token(language)
            .ok_or_else(|| AsrError::Unsupported(format!("language {language:?}")))?;
        let task = match task {
            Task::Transcribe => t.transcribe,
            Task::Translate => t.translate,
        };
        Ok(vec![t.sot, lang, task])
    }

    /// `get_prompt(tokenizer, previous_tokens, without_timestamps=True, hotwords=...)` as the
    /// batched pipeline calls it: `initial_prompt` is encoded as is (no leading space), the
    /// hotwords with one, each cut to fit half the context.
    ///
    /// # Errors
    ///
    /// [`AsrError::Unsupported`] for an unknown language, [`AsrError::Backend`] when the
    /// tokenizer fails.
    pub(crate) fn prompt(
        &self,
        language: &str,
        task: Task,
        hotwords: Option<&str>,
        initial_prompt: Option<&str>,
    ) -> Result<Prompt, AsrError> {
        let start_sequence = self.start_sequence(language, task)?;
        let previous = match initial_prompt {
            Some(text) => self.encode(text)?,
            None => Vec::new(),
        };
        let hotwords = hotwords.map(py_strip).filter(|h| !h.is_empty());
        let mut tokens = Vec::new();
        if !previous.is_empty() || hotwords.is_some() {
            tokens.push(self.manifest.tokens.sot_prev);
            if let Some(h) = hotwords {
                let mut ids = self.encode(&format!(" {h}"))?;
                if ids.len() >= HALF_CONTEXT {
                    ids.truncate(HALF_CONTEXT - 1);
                }
                tokens.extend(ids);
            }
            let keep = previous.len().saturating_sub(HALF_CONTEXT - 1);
            tokens.extend_from_slice(&previous[keep..]);
        }
        tokens.extend_from_slice(&start_sequence);
        tokens.push(self.manifest.tokens.no_timestamps);
        Ok(Prompt {
            tokens,
            start_sequence,
        })
    }

    /// `get_suppressed_tokens(tokenizer, [-1])`: the model's non-speech tokens (the manifest's
    /// `suppress_tokens`, from `generation_config.json`) and the task and start tokens, sorted.
    #[must_use]
    pub(crate) fn suppress_tokens(&self) -> Vec<u32> {
        let t = self.manifest.tokens;
        let mut ids = self.manifest.suppress_tokens.clone();
        ids.extend([
            t.transcribe,
            t.translate,
            t.sot,
            t.sot_prev,
            t.sot_lm,
            t.no_speech,
        ]);
        ids.sort_unstable();
        ids.dedup();
        ids
    }

    /// Token ids of `text`, without special tokens (`Tokenizer.encode`).
    ///
    /// # Errors
    ///
    /// [`AsrError::Backend`] when the tokenizer fails.
    pub fn encode(&self, text: &str) -> Result<Vec<u32>, AsrError> {
        self.tokenizer
            .encode(text, false)
            .map(|e| e.get_ids().to_vec())
            .map_err(|e| AsrError::Backend(format!("tokenizer: {e}")))
    }

    /// `Tokenizer.decode`: the text of the tokens below `<|endoftext|>`.
    ///
    /// # Errors
    ///
    /// [`AsrError::Backend`] when the tokenizer fails.
    pub fn decode(&self, tokens: &[u32]) -> Result<String, AsrError> {
        let eot = self.manifest.tokens.eot;
        let text: Vec<u32> = tokens.iter().copied().filter(|t| *t < eot).collect();
        self.tokenizer
            .decode(&text, true)
            .map_err(|e| AsrError::Backend(format!("tokenizer: {e}")))
    }
}
