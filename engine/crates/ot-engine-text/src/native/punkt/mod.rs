//! `Text.Sentences` on `ot-engine-assemble`'s Punkt port: NLTK's `span_tokenize` with the
//! `punkt_tab` parameters of the language, the splitter the transcript assembly already uses, so
//! a search sentence and a transcript sentence end at the same place.
//!
//! This is the whole of what search chunking decided in Python before the engine took it over
//! (NLTK 3.10.4, `sent_tokenize`'s model loading and a regular-expression fallback): the
//! language label picks one of NLTK's 18 models; a label without a model falls to the English
//! one unless the text is in a script punkt cannot read, which goes to the private `fallback`
//! module (the private `language` module holds the rule). The goldens of
//! `tests/sentences_goldens.rs` hold it equal to the Python it replaced, case for case.

mod fallback;
mod language;

use std::collections::BTreeMap;
use std::path::Path;

use ot_engine_assemble::{PunktError, PunktTokenizer};
use ot_engine_core::EngineError;

use super::spacy::span_u32;
use crate::backend::{CodePointRange, SentenceSplitter};

/// The splitter's revision: the port, the model family and the language rule.
pub(crate) const PUNKT_REVISION: &str = "ot-engine-assemble-punkt+nltk-punkt_tab+language-rule-1";

/// Punkt with the parameters of every language installed.
#[derive(Debug, Clone)]
pub struct PunktSentences {
    english: PunktTokenizer,
    /// The other languages that have a model on disk, by their directory name.
    others: BTreeMap<&'static str, PunktTokenizer>,
}

impl PunktSentences {
    /// The models under `root` (NLTK's `tokenizers/punkt_tab`, one directory per language).
    ///
    /// English is required. Another language whose directory is absent is split by English, as
    /// NLTK's loader did; a directory that is there but cannot be read is an error, so a damaged
    /// model never turns into a different split without a word.
    ///
    /// # Errors
    ///
    /// [`PunktError`] when the English model, or one that is present, is missing a file or is
    /// malformed.
    pub fn load(root: &Path) -> Result<Self, PunktError> {
        let english = PunktTokenizer::from_dir(&root.join("english"))?;
        let mut others = BTreeMap::new();
        for (_, dir) in language::LANGUAGES {
            let path = root.join(dir);
            if dir != "english" && path.is_dir() {
                others.insert(dir, PunktTokenizer::from_dir(&path)?);
            }
        }
        Ok(Self { english, others })
    }

    fn tokenizer(&self, language: &str) -> &PunktTokenizer {
        language::model_dir(language)
            .and_then(|dir| self.others.get(dir))
            .unwrap_or(&self.english)
    }

    fn spans(&self, text: &str, language: &str) -> Vec<(usize, usize)> {
        if text.chars().all(fallback::is_space) {
            return Vec::new();
        }
        if language::punkt_can_read(text, language) {
            self.tokenizer(language).span_tokenize(text)
        } else {
            fallback::spans(text)
        }
    }
}

impl SentenceSplitter for PunktSentences {
    fn revision(&self) -> &str {
        PUNKT_REVISION
    }

    fn split(
        &self,
        texts: &[String],
        language: &str,
    ) -> Result<Vec<Vec<CodePointRange>>, EngineError> {
        texts
            .iter()
            .map(|t| {
                self.spans(t, language)
                    .into_iter()
                    .map(|(start, end)| {
                        Ok(CodePointRange {
                            start: span_u32(start)?,
                            end: span_u32(end)?,
                        })
                    })
                    .collect()
            })
            .collect()
    }
}
