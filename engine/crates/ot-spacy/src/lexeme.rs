//! Lexemes and their attribute getters, as `Vocab._new_lexeme` computes them for English.
//!
//! spaCy builds each lexeme once from its text with `vocab.lex_attr_getters`
//! (`spacy/vocab.pyx:223-244`): the base getters of `spacy/lang/lex_attrs.py` (`LEX_ATTRS`),
//! English's `like_num` (`spacy/lang/en/lex_attrs.py`), `is_stop` over English's
//! `STOP_WORDS` (`create_vocab`, `vocab.pyx:25-41`) and the NORM chain
//! `util.add_lookups(add_lookups(lower, BASE_NORMS), lexeme_norm)` (`vocab.pyx:34-37,608-611`,
//! `util.py:1273-1292`): the package's `lexeme_norm` table (keyed by string id), then
//! `BASE_NORMS`, then `lower`. A lexeme depends only on its text, so this is a pure function.

use std::collections::HashMap;

use crate::strings::string_id;
use crate::unicode::tables::{BASE_NORMS, NUM_WORDS, ORDINAL_WORDS, STOP_WORDS};
use crate::unicode::{
    is_alpha, is_digit, is_punct_char, is_upper, lower, str_is_digit, str_is_space,
};

/// One string attribute: its text and its string id.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Interned {
    /// The id (`string_id(text)`).
    pub id: u64,
    /// The text.
    pub text: String,
}

impl Interned {
    fn new(text: String) -> Self {
        Self {
            id: string_id(&text),
            text,
        }
    }
}

/// A lexeme: the context-free attributes of one string.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Lexeme {
    /// `ORTH`.
    pub orth: Interned,
    /// Length in code points (`LexemeC.length`).
    pub length: usize,
    /// `LOWER`.
    pub lower: Interned,
    /// `NORM` of the lexeme (a token may override it).
    pub norm: Interned,
    /// `PREFIX`.
    pub prefix: Interned,
    /// `SUFFIX`.
    pub suffix: Interned,
    /// `SHAPE`.
    pub shape: Interned,
    /// `IS_SPACE`.
    pub is_space: bool,
    /// `IS_PUNCT`.
    pub is_punct: bool,
    /// `IS_STOP`.
    pub is_stop: bool,
    /// `LIKE_NUM`.
    pub like_num: bool,
}

/// The lexeme getters of `en_core_web_sm`'s vocabulary.
#[derive(Debug, Clone, Default)]
pub struct Vocab {
    lexeme_norm: HashMap<u64, String>,
}

impl Vocab {
    /// A vocabulary whose NORM getter consults the package's `lexeme_norm` table first.
    pub(crate) fn new(lexeme_norm: HashMap<u64, String>) -> Self {
        Self { lexeme_norm }
    }

    /// The `lexeme_norm` table (string id to norm).
    pub fn lexeme_norm(&self) -> &HashMap<u64, String> {
        &self.lexeme_norm
    }

    /// The NORM getter chain for `text`.
    pub(crate) fn norm(&self, text: &str) -> String {
        if let Some(norm) = self.lexeme_norm.get(&string_id(text)) {
            return norm.clone();
        }
        if let Ok(at) = BASE_NORMS.binary_search_by(|&(k, _)| k.cmp(text))
            && let Some(&(_, norm)) = BASE_NORMS.get(at)
        {
            return norm.to_owned();
        }
        lower(text)
    }

    /// `Vocab.get(text)`: the lexeme of a non-empty string.
    pub fn lexeme(&self, text: &str) -> Lexeme {
        let low = lower(text);
        let is_stop = STOP_WORDS.binary_search(&low.as_str()).is_ok();
        Lexeme {
            orth: Interned::new(text.to_owned()),
            length: text.chars().count(),
            norm: Interned::new(self.norm(text)),
            prefix: Interned::new(text.chars().take(1).collect()),
            suffix: Interned::new(last_chars(text, 3).to_owned()),
            shape: Interned::new(word_shape(text)),
            is_space: str_is_space(text),
            is_punct: text.chars().all(is_punct_char),
            is_stop,
            like_num: like_num(text),
            lower: Interned::new(low),
        }
    }
}

/// `string[-n:]`: the last `n` code points.
fn last_chars(text: &str, n: usize) -> &str {
    let count = text.chars().count();
    let skip = count.saturating_sub(n);
    text.char_indices()
        .nth(skip)
        .map_or("", |(at, _)| text.get(at..).unwrap_or_default())
}

/// `spacy.lang.lex_attrs.word_shape`.
pub(crate) fn word_shape(text: &str) -> String {
    if text.chars().count() >= 100 {
        return "LONG".to_owned();
    }
    let mut shape = String::new();
    let mut last: Option<char> = None;
    let mut seq = 0usize;
    for c in text.chars() {
        let shape_char = if is_alpha(c) {
            if is_upper(c) { 'X' } else { 'x' }
        } else if is_digit(c) {
            'd'
        } else {
            c
        };
        if Some(shape_char) == last {
            seq += 1;
        } else {
            seq = 0;
            last = Some(shape_char);
        }
        if seq < 4 {
            shape.push(shape_char);
        }
    }
    shape
}

/// English `like_num` (`spacy/lang/en/lex_attrs.py`).
pub(crate) fn like_num(text: &str) -> bool {
    let text = ['+', '-', '±', '~']
        .iter()
        .find_map(|p| text.strip_prefix(*p))
        .unwrap_or(text);
    let text = text.replace([',', '.'], "");
    if str_is_digit(&text) {
        return true;
    }
    if text.matches('/').count() == 1
        && let Some((num, denom)) = text.split_once('/')
        && str_is_digit(num)
        && str_is_digit(denom)
    {
        return true;
    }
    let low = lower(&text);
    if NUM_WORDS.contains(&low.as_str()) || ORDINAL_WORDS.contains(&low.as_str()) {
        return true;
    }
    if ["st", "nd", "rd", "th"].iter().any(|s| low.ends_with(s)) {
        let count = low.chars().count();
        let head: String = low.chars().take(count.saturating_sub(2)).collect();
        return str_is_digit(&head);
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shapes() {
        assert_eq!(word_shape("Apple"), "Xxxxx");
        assert_eq!(word_shape("C3PO-1977"), "XdXX-dddd");
        assert_eq!(word_shape("aaaaaaa"), "xxxx");
        assert_eq!(word_shape(&"a".repeat(99)), "xxxx");
        assert_eq!(word_shape(&"a".repeat(100)), "LONG");
        // Titlecase ǅ is alphabetic but not uppercase in Python.
        assert_eq!(word_shape("ǅ²"), "xd");
    }

    #[test]
    fn like_num_follows_english() {
        for yes in [
            "10", "1,000.5", "+5", "~3", "1/2", "twenty", "Third", "21st", "²",
        ] {
            assert!(like_num(yes), "{yes}");
        }
        for no in ["1/2/3", "a/2", "twenty-one", "st", "", "½"] {
            assert!(!like_num(no), "{no}");
        }
    }

    #[test]
    fn norm_chain_prefers_the_table_then_base_norms_then_lower() {
        let mut table = HashMap::new();
        table.insert(string_id("Gonna"), "going to".to_owned());
        let vocab = Vocab::new(table);
        assert_eq!(vocab.norm("Gonna"), "going to");
        assert_eq!(vocab.norm("’s"), "'s");
        assert_eq!(vocab.norm("HELLO"), "hello");
        let lex = vocab.lexeme("The");
        assert!(lex.is_stop && !lex.like_num && !lex.is_punct);
        assert_eq!(lex.suffix.text, "The");
        assert_eq!(vocab.lexeme("hello").suffix.text, "llo");
    }
}
