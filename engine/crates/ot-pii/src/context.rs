//! `LemmaContextAwareEnhancer` (Presidio 2.2.366 `context_aware_enhancers/`) and the keyword
//! list `NlpArtifacts.set_keywords` derives from the lemmas.
//!
//! The tokens, their offsets and lemmas come from the caller: `ot-spacy` through
//! [`crate::Pipeline`], or recorded ones in the parity tests. This module holds no language
//! data of its own.

use ot_spacy::unicode::lower;

use crate::Error;
use crate::ner::NerEntity;

/// One spaCy token as Presidio reads it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Token {
    /// `token.idx`: the code-point offset of the token in the analysed text.
    pub idx: usize,
    /// `len(token)`: the token's length in code points.
    pub len: usize,
    /// `token.lemma_`.
    pub lemma: String,
}

/// The NLP results the recognizers read (Presidio's `NlpArtifacts`): tokens, lemmas, the
/// keywords derived from them, and spaCy's entities.
#[derive(Debug, Clone, Default)]
pub struct NlpArtifacts {
    tokens: Vec<Token>,
    keywords: Vec<String>,
    entities: Vec<NerEntity>,
}

impl NlpArtifacts {
    /// Tokens of one text, and the keyword list Presidio derives from their lemmas.
    ///
    /// `is_stop_or_punct(lemma)` answers `vocab[lemma].is_stop or vocab[lemma].is_punct` for
    /// the **lemma** string (`NlpArtifacts.set_keywords` asks the vocabulary about lemmas, not
    /// about the tokens).
    pub fn new(tokens: Vec<Token>, is_stop_or_punct: impl Fn(&str) -> bool) -> Self {
        let keywords = tokens
            .iter()
            .map(|t| t.lemma.as_str())
            .filter(|k| !is_stop_or_punct(k) && *k != "-PRON-" && *k != "be")
            .flat_map(|k| lower(k).split(':').map(str::to_owned).collect::<Vec<_>>())
            .collect();
        Self {
            tokens,
            keywords,
            entities: Vec::new(),
        }
    }

    /// The same artifacts with spaCy's entities (`doc.ents`, the model's own labels).
    #[must_use]
    pub fn with_entities(mut self, entities: Vec<NerEntity>) -> Self {
        self.entities = entities;
        self
    }

    /// spaCy's entities.
    pub fn entities(&self) -> &[NerEntity] {
        &self.entities
    }

    /// The tokens.
    pub fn tokens(&self) -> &[Token] {
        &self.tokens
    }

    /// `NlpArtifacts.keywords`.
    pub fn keywords(&self) -> &[String] {
        &self.keywords
    }
}

/// The enhancer's parameters (the app uses Presidio's defaults).
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Enhancer {
    pub similarity_factor: f64,
    pub min_score_with_context: f64,
    pub prefix_count: usize,
    pub suffix_count: usize,
}

impl Enhancer {
    #[cfg(test)]
    pub(crate) const DEFAULT: Self = Self {
        similarity_factor: 0.35,
        min_score_with_context: 0.4,
        prefix_count: 5,
        suffix_count: 0,
    };

    /// The score of a result at `start` after context enhancement, given its recognizer's
    /// context words (`substring` matching mode).
    ///
    /// # Errors
    ///
    /// [`Error::Python`] where Presidio raises `ValueError` (no token covers `start`).
    pub(crate) fn enhance(
        &self,
        nlp: &NlpArtifacts,
        start: usize,
        score: f64,
        context: &[&str],
    ) -> Result<f64, Error> {
        if context.is_empty() {
            return Ok(score);
        }
        let surrounding = self.surrounding_words(nlp, start)?;
        let supported = context.iter().any(|word| {
            let word = lower(word);
            surrounding.iter().any(|kw| lower(kw).contains(&word))
        });
        if !supported {
            return Ok(score);
        }
        let boosted = (score + self.similarity_factor).max(self.min_score_with_context);
        Ok(boosted.min(1.0))
    }

    /// `_extract_surrounding_words`: lemmas of up to `prefix_count` keywords before the match's
    /// token (and the token itself), and up to `suffix_count + 1` from it onwards.
    fn surrounding_words(&self, nlp: &NlpArtifacts, start: usize) -> Result<Vec<String>, Error> {
        if nlp.tokens.is_empty() {
            return Ok(vec![String::new()]);
        }
        let index = nlp
            .tokens
            .iter()
            .position(|t| t.idx == start || start < t.idx + t.len)
            .ok_or(Error::Python {
                exception: "ValueError",
                detail: "no token covers the match (LemmaContextAwareEnhancer._find_index_of_match_token)",
            })?;
        let lemmas: Vec<String> = nlp.tokens.iter().map(|t| lower(&t.lemma)).collect();
        let mut words = Vec::new();
        let is_keyword = |l: &str| nlp.keywords.iter().any(|k| k == l);
        let mut remaining = self.prefix_count + 1;
        let mut i = Some(index);
        while let (Some(at), true) = (i, remaining > 0) {
            if let Some(l) = lemmas.get(at).filter(|l| is_keyword(l)) {
                words.push(l.clone());
                remaining -= 1;
            }
            i = at.checked_sub(1);
        }
        let mut remaining = self.suffix_count + 1;
        let mut at = index;
        while at < lemmas.len() && remaining > 0 {
            if let Some(l) = lemmas.get(at).filter(|l| is_keyword(l)) {
                words.push(l.clone());
                remaining -= 1;
            }
            at += 1;
        }
        Ok(words)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn nlp(words: &[(&str, &str)]) -> NlpArtifacts {
        let mut idx = 0;
        let tokens = words
            .iter()
            .map(|(text, lemma)| {
                let t = Token {
                    idx,
                    len: text.chars().count(),
                    lemma: (*lemma).to_owned(),
                };
                idx += text.chars().count() + 1;
                t
            })
            .collect();
        NlpArtifacts::new(tokens, |l| matches!(l, "my" | "is" | "the" | "."))
    }

    #[test]
    fn keywords_drop_stop_words_be_and_split_on_colons() {
        let n = nlp(&[
            ("My", "my"),
            ("acct:", "acct:"),
            ("is", "be"),
            ("Cards", "Card"),
        ]);
        assert_eq!(n.keywords(), ["acct", "", "card"]);
    }

    #[test]
    fn a_context_word_lifts_a_weak_score_to_the_floor() -> Result<(), Error> {
        // "my bank account is 12345678": the match starts at the fifth token.
        let n = nlp(&[
            ("my", "my"),
            ("bank", "bank"),
            ("account", "account"),
            ("is", "be"),
            ("12345678", "12345678"),
        ]);
        let start = n.tokens().get(4).map_or(0, |t| t.idx);
        let e = Enhancer::DEFAULT;
        assert_eq!(e.enhance(&n, start, 0.05, &["account"])?, 0.4);
        assert_eq!(e.enhance(&n, start, 0.5, &["acc"])?, 0.85);
        assert_eq!(e.enhance(&n, start, 0.05, &["visa"])?, 0.05);
        assert_eq!(e.enhance(&n, start, 0.9, &["bank"])?, 1.0);
        Ok(())
    }

    #[test]
    fn only_five_keywords_back_count() -> Result<(), Error> {
        let words = [
            ("bank", "bank"),
            ("a", "a"),
            ("b", "b"),
            ("c", "c"),
            ("d", "d"),
            ("e", "e"),
            ("123", "123"),
        ];
        let n = nlp(&words);
        let start = n.tokens().get(6).map_or(0, |t| t.idx);
        assert_eq!(Enhancer::DEFAULT.enhance(&n, start, 0.05, &["bank"])?, 0.05);
        Ok(())
    }
}
