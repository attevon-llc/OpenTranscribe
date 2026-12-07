//! A transcript's words as CTC targets (`docs/design/v080_alignment_flag_plan.md` section 2.2,
//! step 1).
//!
//! WhisperX v3.8.6 (`whisperx/alignment.py`, `align()`) lowercases the text, writes spaces as the
//! model's word delimiter `|`, keeps the characters the model's dictionary has and maps every other
//! non-space character to a **wildcard** column. Two departures, both so every word owns at least
//! one frame (the word invariant `start < end` the engine keeps):
//!
//! - punctuation and symbols outside the dictionary (anything neither alphabetic nor numeric) are
//!   dropped instead of becoming wildcards: Whisper attaches them to words (`" everybody,"`), and
//!   a wildcard there would take a frame of speech from the word;
//! - a word left with no character at all (a lone `-`) becomes one wildcard, so it still gets a
//!   span between its neighbours.
//!
//! Letters and digits outside the dictionary (`1990`, a foreign script) are wildcards, as in
//! WhisperX.

use std::collections::HashMap;

/// A CTC model's dictionary as the aligner reads it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Vocabulary {
    /// Lowercased token text → id; only single-character tokens (the characters the model spells
    /// words with) and the delimiter take part.
    ids: HashMap<char, u32>,
    /// The CTC blank.
    blank: u32,
    /// The word delimiter's id (`|`), when the model has one.
    delimiter: Option<u32>,
    /// Columns of the model's emissions; the wildcard is the column after them.
    width: u32,
}

/// The word delimiter of wav2vec2 CTC vocabularies (`Wav2Vec2CTCTokenizer.word_delimiter_token`).
pub const DELIMITER: char = '|';

impl Vocabulary {
    /// The vocabulary of a CTC head: `tokens` in id order and the blank's id.
    ///
    /// Tokens of more than one character (`<pad>`, `<unk>`, `<s>`) never match a character and
    /// are left out; a token whose lowercase is already taken keeps the first id (WhisperX builds
    /// `{c.lower(): i}` the same way, last one winning, but no shipped vocabulary has both cases).
    #[must_use]
    pub fn new(tokens: &[String], blank: u32) -> Self {
        let mut ids = HashMap::new();
        for (id, token) in tokens.iter().enumerate() {
            let mut chars = token.chars().flat_map(char::to_lowercase);
            if let (Some(c), None) = (chars.next(), chars.next())
                && let Ok(id) = u32::try_from(id)
            {
                ids.entry(c).or_insert(id);
            }
        }
        let delimiter = ids.get(&DELIMITER).copied();
        Self {
            ids,
            blank,
            delimiter,
            width: u32::try_from(tokens.len()).unwrap_or(u32::MAX),
        }
    }

    /// The CTC blank.
    #[must_use]
    pub const fn blank(&self) -> u32 {
        self.blank
    }

    /// The wildcard's column: one past the model's.
    #[must_use]
    pub const fn wildcard(&self) -> u32 {
        self.width
    }

    /// The id of `c` (already lowercase), if the model spells with it.
    fn id(&self, c: char) -> Option<u32> {
        self.ids.get(&c).copied().filter(|&id| id != self.blank)
    }
}

/// A chunk's CTC targets and which word each one spells.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Targets {
    /// Token ids, the wildcard being [`Vocabulary::wildcard`].
    pub ids: Vec<u32>,
    /// For each target, the word it belongs to; `None` for a delimiter.
    pub word: Vec<Option<usize>>,
}

impl Targets {
    /// Whether any target is the wildcard (the emissions then need its column).
    #[must_use]
    pub fn has_wildcard(&self, vocab: &Vocabulary) -> bool {
        self.ids.contains(&vocab.wildcard())
    }
}

/// The targets of `words`, in order, delimited by `|` when the model has it.
#[must_use]
pub fn targets(words: &[&str], vocab: &Vocabulary) -> Targets {
    let mut out = Targets::default();
    for (w, word) in words.iter().enumerate() {
        if w > 0
            && let Some(d) = vocab.delimiter
        {
            out.ids.push(d);
            out.word.push(None);
        }
        let before = out.ids.len();
        for c in word.chars().flat_map(char::to_lowercase) {
            if c.is_whitespace() || c == DELIMITER {
                continue;
            }
            match vocab.id(c) {
                Some(id) => out.ids.push(id),
                None if c.is_alphanumeric() => out.ids.push(vocab.wildcard()),
                None => continue,
            }
            out.word.push(Some(w));
        }
        if out.ids.len() == before {
            out.ids.push(vocab.wildcard());
            out.word.push(Some(w));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `facebook/wav2vec2-base-960h`'s vocab.json in id order.
    fn base_960h() -> Vocabulary {
        let tokens: Vec<String> = [
            "<pad>", "<s>", "</s>", "<unk>", "|", "E", "T", "A", "O", "N", "I", "H", "S", "R", "D",
            "L", "U", "M", "W", "C", "F", "G", "Y", "P", "B", "V", "K", "'", "X", "J", "Q", "Z",
        ]
        .iter()
        .map(|s| (*s).to_string())
        .collect();
        Vocabulary::new(&tokens, 0)
    }

    #[test]
    fn letters_are_lowercased_and_words_delimited() {
        let v = base_960h();
        let t = targets(&[" Hello", " it's"], &v);
        // h e l l o | i t ' s
        assert_eq!(t.ids, vec![11, 5, 15, 15, 8, 4, 10, 6, 27, 12]);
        assert_eq!(
            t.word,
            vec![
                Some(0),
                Some(0),
                Some(0),
                Some(0),
                Some(0),
                None,
                Some(1),
                Some(1),
                Some(1),
                Some(1)
            ]
        );
        assert!(!t.has_wildcard(&v));
    }

    #[test]
    fn punctuation_is_dropped_and_other_characters_are_wildcards() {
        let v = base_960h();
        let w = v.wildcard();
        assert_eq!(w, 32);
        // "everybody," keeps its letters only; "1990" is four wildcards; "café" ends in one.
        let t = targets(&[" in", " 1990,", " café."], &v);
        assert_eq!(t.ids, vec![10, 9, 4, w, w, w, w, 4, 19, 7, 20, w]);
        assert!(t.has_wildcard(&v));
    }

    #[test]
    fn a_word_with_nothing_to_spell_is_one_wildcard() {
        let v = base_960h();
        let t = targets(&[" so", " -", " ok"], &v);
        assert_eq!(t.ids, vec![12, 8, 4, v.wildcard(), 4, 8, 26]);
        assert_eq!(t.word[3], Some(1));
    }

    #[test]
    fn special_tokens_and_the_blank_never_match_a_character() {
        let v = base_960h();
        assert_eq!(v.id('<'), None);
        assert_eq!(v.blank(), 0);
        let no_delimiter = Vocabulary::new(&["<pad>".into(), "a".into(), "b".into()], 0);
        assert_eq!(targets(&["a", "b"], &no_delimiter).ids, vec![1, 2]);
    }
}
