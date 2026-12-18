//! NLTK's Punkt sentence tokenizer, inference only, for the English model.
//!
//! This is a port of `nltk.tokenize.punkt.PunktSentenceTokenizer.span_tokenize` (NLTK 3.10.4,
//! realigned boundaries) over parameters read from the `punkt_tab` files NLTK ships; training is
//! not ported. Offsets are in code points, as Python's are, so the spans equal NLTK's span for
//! span.
//!
//! The pieces follow the Python: [`words`] (the word tokenizer and the token properties),
//! [`annotate`] (the two annotation passes of Kiss and Strunk), and [`boundaries`] (the candidate
//! sentence ends, the slices between them, and the realignment of closing punctuation).
//!
//! Character classes are the Python's for ASCII and Latin text, for whitespace (Unicode
//! `White_Space`, which is what the `regex` module's `\s` means) and for decimal digits (a
//! generated table). Two classes use the standard library's nearest predicate: a letter before a
//! period (`[^\W\d]`) is `char::is_alphabetic` or `_`, which leaves out a bare combining mark,
//! and "upper" and "lower" are `char::is_uppercase` and `is_lowercase`, which follow a newer
//! Unicode version than Python 3.12's. Text that depends on those differences is not in any
//! golden.

mod annotate;
mod boundaries;
mod decimal_digits;
mod params;
mod words;

use std::path::Path;

pub use params::PunktError;
pub(crate) use params::PunktParams;

/// A Punkt sentence tokenizer with its parameters.
#[derive(Debug, Clone)]
pub struct PunktTokenizer {
    params: PunktParams,
}

impl PunktTokenizer {
    /// A tokenizer over `params`.
    #[must_use]
    pub(crate) fn new(params: PunktParams) -> Self {
        Self { params }
    }

    /// A tokenizer over the model files in `dir` (NLTK's
    /// `tokenizers/punkt_tab/english`).
    ///
    /// # Errors
    ///
    /// A file is missing, unreadable or malformed.
    pub fn from_dir(dir: &Path) -> Result<Self, PunktError> {
        Ok(Self::new(PunktParams::from_dir(dir)?))
    }

    /// The `(start, end)` span of each sentence of `text`, in code points; NLTK's
    /// `span_tokenize(text, realign_boundaries=True)`.
    #[must_use]
    pub fn span_tokenize(&self, text: &str) -> Vec<(usize, usize)> {
        let chars: Vec<char> = text.chars().collect();
        let slices = boundaries::slices_from_text(&self.params, &chars);
        boundaries::realign_boundaries(&chars, &slices)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tokenizer() -> PunktTokenizer {
        let mut params = PunktParams::default();
        params.abbrev_types.insert("dr".to_owned());
        PunktTokenizer::new(params)
    }

    fn sentences(text: &str) -> Vec<String> {
        let chars: Vec<char> = text.chars().collect();
        tokenizer()
            .span_tokenize(text)
            .into_iter()
            .map(|(a, b)| chars[a..b].iter().collect())
            .collect()
    }

    #[test]
    fn a_period_ends_a_sentence_unless_it_closes_an_abbreviation() {
        assert_eq!(
            sentences("Dr. Smith went home. He ran."),
            ["Dr. Smith went home.", "He ran."]
        );
    }

    #[test]
    fn closing_punctuation_stays_with_its_sentence() {
        assert_eq!(
            sentences("(See above.) Next one."),
            ["(See above.)", "Next one."]
        );
        assert_eq!(
            sentences("He said \"stop.\" Then left."),
            ["He said \"stop.\"", "Then left."]
        );
    }

    #[test]
    fn offsets_count_code_points_not_bytes() {
        assert_eq!(
            tokenizer().span_tokenize("Café ouvert. Très bien."),
            [(0, 12), (13, 23)]
        );
    }

    #[test]
    fn blank_text_has_no_sentences() {
        assert!(tokenizer().span_tokenize("").is_empty());
        assert!(tokenizer().span_tokenize("   ").is_empty());
    }

    #[test]
    fn trailing_whitespace_is_not_part_of_the_last_sentence() {
        assert_eq!(sentences("One. Two.  \n"), ["One.", "Two."]);
    }
}
