//! GLiNER's word splitter (`words_splitter_type = "whitespace"`): gliner 0.2.30
//! `data_processing/tokenizer.py`, `WhitespaceTokenSplitter`, which yields every match of
//! `re.compile(r"\w+(?:[-_]\w+)*|\S")` with its start and end.
//!
//! Python's `re` decides `\w` (`str.isalnum()` or `_`) and `\s` (`str.isspace()`) on its own
//! Unicode version, so both come from the tables recorded from the oracle interpreter
//! (`data/python_unicode.json`); offsets are code points, as Python's string indices.

use crate::Error;
use crate::unicode::{Ranges, Unicode, in_ranges};

/// One word: its code-point range in the text.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Word {
    /// Start, inclusive.
    pub start: usize,
    /// End, exclusive.
    pub end: usize,
}

/// `WhitespaceTokenSplitter`, with Python `re`'s `\w` and `\s`.
#[derive(Debug, Clone)]
pub struct WordSplitter {
    word: Ranges,
    space: Ranges,
}

impl WordSplitter {
    /// Loads the recorded `\w` and `\s` tables.
    ///
    /// # Errors
    ///
    /// [`Error::Data`] when the bundled tables do not decode (a build defect).
    pub fn new() -> Result<Self, Error> {
        let unicode = Unicode::load()?;
        Ok(Self {
            word: unicode.re_word,
            space: unicode.re_space,
        })
    }

    fn is_word(&self, c: char) -> bool {
        in_ranges(&self.word, c)
    }

    /// The words of `chars`, in order.
    ///
    /// The first alternative is tried first: a run of `\w`, then as many `[-_]` + run of `\w`
    /// as follow (a separator not followed by a word character ends the match before it, as
    /// the regex backtracks out of the group). Otherwise any one character that is not `\s`.
    pub fn split(&self, chars: &[char]) -> Vec<Word> {
        let word_at = |i: usize| chars.get(i).is_some_and(|&c| self.is_word(c));
        let mut out = Vec::new();
        let mut i = 0;
        while let Some(&c) = chars.get(i) {
            if self.is_word(c) {
                let start = i;
                while word_at(i) {
                    i += 1;
                }
                while chars.get(i).is_some_and(|&s| s == '-' || s == '_') && word_at(i + 1) {
                    i += 1;
                    while word_at(i) {
                        i += 1;
                    }
                }
                out.push(Word { start, end: i });
            } else {
                if !in_ranges(&self.space, c) {
                    out.push(Word {
                        start: i,
                        end: i + 1,
                    });
                }
                i += 1;
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn words(text: &str) -> Vec<String> {
        let chars: Vec<char> = text.chars().collect();
        let Ok(splitter) = WordSplitter::new() else {
            return Vec::new();
        };
        splitter
            .split(&chars)
            .into_iter()
            .map(|w| chars[w.start..w.end].iter().collect())
            .collect()
    }

    #[test]
    fn joins_hyphens_and_splits_punctuation_like_python() {
        // Python: [m.group() for m in re.finditer(r"\w+(?:[-_]\w+)*|\S", s)]
        assert_eq!(
            words("Call 555-0100, e-mail jo_ann@x.org -- ok- -no"),
            [
                "Call", "555-0100", ",", "e-mail", "jo_ann", "@", "x", ".", "org", "-", "-", "ok",
                "-", "-", "no"
            ]
        );
        // Non-ASCII letters and digits are `\w` in Python 3; ` ` and `　` are `\s`.
        assert_eq!(
            words("Núñez-Çelik\u{a0}李先生\u{3000}٣٤ ✓"),
            ["Núñez-Çelik", "李先生", "٣٤", "✓"]
        );
        assert!(words(" \n\t").is_empty());
    }

    #[test]
    fn offsets_are_code_points() {
        let chars: Vec<char> = "😀 Zoë…".chars().collect();
        let got = WordSplitter::new()
            .map(|s| s.split(&chars))
            .unwrap_or_default();
        assert_eq!(
            got,
            [
                Word { start: 0, end: 1 },
                Word { start: 2, end: 5 },
                Word { start: 5, end: 6 }
            ]
        );
    }
}
