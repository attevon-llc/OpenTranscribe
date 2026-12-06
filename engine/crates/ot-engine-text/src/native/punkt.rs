//! `Text.Sentences` on `ot-engine-assemble`'s Punkt port: NLTK's `span_tokenize` with the
//! `punkt_tab` English parameters, the splitter the transcript assembly already uses, so a
//! search sentence and a transcript sentence end at the same place. Every language is split
//! with the English parameters, as NLTK's `sent_tokenize` does by default.

use std::path::Path;

use ot_engine_assemble::{PunktError, PunktTokenizer};
use ot_engine_core::EngineError;

use super::spacy::span_u32;
use crate::backend::{CodePointRange, SentenceSplitter};

/// The splitter's revision: the port and the parameters it reads.
pub const PUNKT_REVISION: &str = "ot-engine-assemble-punkt+nltk-punkt_tab-english";

/// Punkt with the English parameters.
#[derive(Debug, Clone)]
pub struct PunktSentences(PunktTokenizer);

impl PunktSentences {
    /// The parameters in `dir` (NLTK's `tokenizers/punkt_tab/english`).
    ///
    /// # Errors
    ///
    /// [`PunktError`] when a file is missing or malformed.
    pub fn load(dir: &Path) -> Result<Self, PunktError> {
        Ok(Self(PunktTokenizer::from_dir(dir)?))
    }
}

impl SentenceSplitter for PunktSentences {
    fn revision(&self) -> &str {
        PUNKT_REVISION
    }

    fn split(
        &self,
        texts: &[String],
        _language: &str,
    ) -> Result<Vec<Vec<CodePointRange>>, EngineError> {
        texts
            .iter()
            .map(|t| {
                self.0
                    .span_tokenize(t)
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
