//! spaCy and the analyzer together: `AnalyzerEngine.analyze(text, language="en")` with the
//! app's `SpacyNlpEngine` (`en_core_web_sm`) replaced by `ot-spacy`.
//!
//! `SpacyNlpEngine.process_text` runs the whole pipeline and `_doc_to_nlp_artifact` keeps, per
//! token, `token.idx` and `token.lemma_`, plus `doc.ents`; `NlpArtifacts.set_keywords` asks the
//! vocabulary about each **lemma** (`vocab[lemma].is_stop or vocab[lemma].is_punct`). A lexeme
//! depends only on its text (`ot_spacy::lexeme`), except the empty string: `vocab[""]` is
//! spaCy's `EMPTY_LEXEME` (orth 0), every flag off.

use std::path::Path;

use ot_spacy::lexeme::Vocab;
use ot_spacy::{Document, Language};

use crate::context::{NlpArtifacts, Token};
use crate::gliner::GlinerRecognizer;
use crate::ner::NerEntity;
use crate::{Analyzer, Error, RecognizerResult};

/// `pii_presidio._MAX_CHARS`: the app analyses a segment in pieces of this many code points.
pub(crate) const MAX_CHARS: usize = 2000;

/// `text[base : base + MAX_CHARS]` for `base` in `range(0, len(text), MAX_CHARS)`: each piece
/// with its code-point offset in `text`, as `detect_pii` cuts a segment.
pub fn chunks(text: &str) -> Vec<(usize, &str)> {
    let starts: Vec<usize> = text
        .char_indices()
        .map(|(byte, _)| byte)
        .step_by(MAX_CHARS)
        .collect();
    starts
        .iter()
        .enumerate()
        .map(|(n, &from)| {
            let to = starts.get(n + 1).copied().unwrap_or(text.len());
            (n * MAX_CHARS, text.get(from..to).unwrap_or_default())
        })
        .collect()
}

/// `vocab[lemma].is_stop or vocab[lemma].is_punct`, the question `NlpArtifacts.set_keywords`
/// asks about each lemma.
pub fn lemma_is_stop_or_punct(vocab: &Vocab, lemma: &str) -> bool {
    !lemma.is_empty() && {
        let lex = vocab.lexeme(lemma);
        lex.is_stop || lex.is_punct
    }
}

impl NlpArtifacts {
    /// Presidio's artifacts of a document `ot-spacy` processed, with `vocab` answering the
    /// keyword question about each lemma.
    pub(crate) fn from_document(doc: &Document, vocab: &Vocab) -> Self {
        let tokens = doc
            .doc
            .tokens
            .iter()
            .zip(&doc.annotations)
            .map(|(t, a)| Token {
                idx: t.idx,
                len: t.text().chars().count(),
                lemma: a.lemma_str().to_owned(),
            })
            .collect();
        let entities = doc
            .ents
            .iter()
            .map(|e| NerEntity {
                label: e.label.clone(),
                start: e.start_char,
                end: e.end_char,
            })
            .collect();
        Self::new(tokens, |lemma| lemma_is_stop_or_punct(vocab, lemma)).with_entities(entities)
    }
}

/// `en_core_web_sm` on `ot-spacy` and the [`Analyzer`].
#[derive(Debug)]
pub struct Pipeline {
    language: Language,
    analyzer: Analyzer,
}

impl Pipeline {
    /// Both parts, already loaded.
    pub(crate) fn new(language: Language, analyzer: Analyzer) -> Self {
        Self { language, analyzer }
    }

    /// Load `en_core_web_sm-3.8.0` (package directory or wheel) and the analyzer.
    ///
    /// # Errors
    ///
    /// [`Error::Spacy`] when the package does not load, and [`Analyzer::new`]'s errors.
    pub fn load(package: &Path) -> Result<Self, Error> {
        Ok(Self::new(Language::load(package)?, Analyzer::new()?))
    }

    /// The analyzer.
    pub fn analyzer(&self) -> &Analyzer {
        &self.analyzer
    }

    /// The spaCy pipeline, for a caller that also wants its entities (the engine's `Text.Ner`
    /// shares this one load with `Text.DetectPii`).
    pub fn language(&self) -> &Language {
        &self.language
    }

    /// `SpacyNlpEngine.process_text(text, "en")`.
    ///
    /// # Errors
    ///
    /// [`Error::Spacy`] (a text over spaCy's `max_length`, a tokenizer failure).
    pub fn nlp(&self, text: &str) -> Result<NlpArtifacts, Error> {
        let doc = self.language.call(text)?;
        Ok(NlpArtifacts::from_document(
            &doc,
            self.language.tokenizer().vocab(),
        ))
    }

    /// `AnalyzerEngine.analyze(text, language="en")` of the app's analyzer, with GLiNER when
    /// `gliner` is given ([`Analyzer::analyze_with`]).
    ///
    /// # Errors
    ///
    /// [`Pipeline::nlp`]'s and [`Analyzer::analyze_with`]'s errors.
    pub fn analyze(
        &self,
        text: &str,
        gliner: Option<&GlinerRecognizer>,
    ) -> Result<Vec<RecognizerResult>, Error> {
        let nlp = self.nlp(text)?;
        self.analyzer.analyze_with(text, &nlp, gliner)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chunks_cut_every_max_chars_code_points() {
        let text = format!("{}{}", "é".repeat(MAX_CHARS), "ab");
        let got = chunks(&text);
        assert_eq!(got.len(), 2);
        assert_eq!(got.get(1), Some(&(MAX_CHARS, "ab")));
        assert_eq!(got.first().map(|(_, s)| s.chars().count()), Some(MAX_CHARS));
        assert!(chunks("").is_empty());
    }
}
