//! `Tokenizer.split_to_word_tokens` (`faster_whisper/tokenizer.py:150-212` at v1.2.1): the
//! words word timestamps group tokens by.
//!
//! The split only needs `decode_with_timestamps` of token runs, so it takes that as a function
//! and stays free of any tokenizer library; the caller passes the model's tokenizer (the
//! `tokenizers` crate on `tokenizer.json`, the library faster-whisper calls), decoding with
//! special tokens skipped and timestamp tokens written as `<|1.24|>`.
//!
//! A model whose tokenizer keeps every space its own token (CrisperWhisper retokenized Whisper so:
//! its vocabulary has the bare space and no space-prefixed word, [`WordSpacing::of_vocab`]) has a
//! pause between two words, not the start of the next one, in that token. Its authors' word
//! timing (the `crisper_whisper` branch of `nyrahealth/transformers`, `tokenization_whisper.py`'s
//! `_split_tokens_on_spaces` and `_collate_word_timestamps`) makes the space a word of its own,
//! starts a new word after it and drops it once timed: [`WordSpacing::Separate`] and
//! [`join_pauses`].

use super::py_strip;

/// Languages written without spaces, where words split at every whole character.
const NO_SPACE_LANGUAGES: [&str; 6] = ["zh", "ja", "th", "lo", "my", "yue"];

/// Python's `string.punctuation`.
const PUNCTUATION: &str = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~";

/// The byte-level BPE's space (`Ġ`, byte 0x20).
const SPACE_TOKEN: &str = "\u{120}";

/// Words and their tokens.
pub(crate) type WordSplit = (Vec<String>, Vec<Vec<u32>>);

/// How a model's tokenizer writes the space before a word.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum WordSpacing {
    /// In the word's first token (` world`), as OpenAI's tokenizer does.
    #[default]
    Attached,
    /// As a token of its own (` ` then `world`), as CrisperWhisper's does: the space is a pause.
    Separate,
}

impl WordSpacing {
    /// [`Self::Separate`] for a vocabulary whose only space-prefixed token is the bare space.
    pub fn of_vocab<'a>(tokens: impl IntoIterator<Item = &'a String>) -> Self {
        let (mut bare, mut prefixed) = (false, false);
        for token in tokens {
            if token == SPACE_TOKEN {
                bare = true;
            } else if token.starts_with(SPACE_TOKEN) {
                prefixed = true;
            }
        }
        if bare && !prefixed {
            Self::Separate
        } else {
            Self::Attached
        }
    }
}

/// `split_to_word_tokens`: `tokens` (text tokens and `<|endoftext|>`) as words of the language
/// `language`, through `decode` (`decode_with_timestamps`); ids at or above `eot` are special.
/// With [`WordSpacing::Separate`] a bare space is a word and the next piece starts another.
///
/// # Errors
///
/// What `decode` returns.
pub fn split_to_word_tokens<E>(
    tokens: &[u32],
    eot: u32,
    language: &str,
    spacing: WordSpacing,
    mut decode: impl FnMut(&[u32]) -> Result<String, E>,
) -> Result<WordSplit, E> {
    if NO_SPACE_LANGUAGES.contains(&language) {
        split_tokens_on_unicode(tokens, &mut decode)
    } else {
        split_tokens_on_spaces(tokens, eot, spacing, &mut decode)
    }
}

/// Drops the pauses (words that are a bare space) of a [`WordSpacing::Separate`] split once they
/// are timed, giving the word after each one its leading space, so the words read as every other
/// Whisper model's do and start where the speech does, not where the pause did. `text` is the
/// word's text in `T`.
pub fn join_pauses<T>(words: Vec<T>, mut text: impl FnMut(&mut T) -> &mut String) -> Vec<T> {
    let mut out: Vec<T> = Vec::with_capacity(words.len());
    let mut pause = false;
    for mut word in words {
        let t = text(&mut word);
        if t == " " {
            pause = true;
            continue;
        }
        if std::mem::take(&mut pause) && !t.starts_with(' ') {
            t.insert(0, ' ');
        }
        out.push(word);
    }
    out
}

/// `split_tokens_on_unicode`: a word ends wherever the tokens so far decode to whole
/// characters.
fn split_tokens_on_unicode<E>(
    tokens: &[u32],
    decode: &mut impl FnMut(&[u32]) -> Result<String, E>,
) -> Result<WordSplit, E> {
    const REPLACEMENT: char = '\u{fffd}';
    let full: Vec<char> = decode(tokens)?.chars().collect();
    let (mut words, mut word_tokens, mut current) = (Vec::new(), Vec::new(), Vec::new());
    let mut offset = 0usize;
    for &t in tokens {
        current.push(t);
        let decoded = decode(&current)?;
        // Python indexes code points, so positions count chars.
        let replacement = decoded
            .chars()
            .position(|c| c == REPLACEMENT)
            .map(|i| i + offset);
        let complete = match replacement {
            None => true,
            Some(i) => full.get(i) == Some(&REPLACEMENT),
        };
        if complete {
            offset += decoded.chars().count();
            words.push(decoded);
            word_tokens.push(std::mem::take(&mut current));
        }
    }
    Ok((words, word_tokens))
}

/// `split_tokens_on_spaces`: whole-character pieces joined into words that start with a space,
/// a special token or punctuation (or, [`WordSpacing::Separate`], follow a bare space).
fn split_tokens_on_spaces<E>(
    tokens: &[u32],
    eot: u32,
    spacing: WordSpacing,
    decode: &mut impl FnMut(&[u32]) -> Result<String, E>,
) -> Result<WordSplit, E> {
    let (subwords, subword_tokens) = split_tokens_on_unicode(tokens, decode)?;
    let (mut words, mut word_tokens): WordSplit = (Vec::new(), Vec::new());
    for (subword, toks) in subwords.into_iter().zip(subword_tokens) {
        let special = toks.first().is_some_and(|&t| t >= eot);
        let with_space = subword.starts_with(' ');
        let punctuation = PUNCTUATION.contains(py_strip(&subword));
        let after_pause =
            spacing == WordSpacing::Separate && words.last().is_some_and(|w: &String| w == " ");
        match (words.last_mut(), word_tokens.last_mut()) {
            (Some(w), Some(wt)) if !(special || with_space || punctuation || after_pause) => {
                w.push_str(&subword);
                wt.extend(toks);
            }
            _ => {
                words.push(subword);
                word_tokens.push(toks);
            }
        }
    }
    Ok((words, word_tokens))
}

#[cfg(test)]
mod tests {
    use std::convert::Infallible;

    use super::*;

    /// A toy byte-level vocabulary: ids 0..=5 are text pieces, 7 is `<|endoftext|>` (decoded
    /// as nothing, as special tokens are skipped); 4 and 5 are the two halves of "é", so either
    /// alone decodes to U+FFFD.
    fn decode(ids: &[u32]) -> Result<String, Infallible> {
        let mut bytes = Vec::new();
        for id in ids {
            bytes.extend_from_slice(match id {
                0 => b" Hello".as_slice(),
                1 => b",",
                2 => b" wor",
                3 => b"ld",
                4 => &[0xC3],
                5 => &[0xA9],
                8 => b" ",
                9 => b"so",
                10 => b"on",
                _ => b"",
            });
        }
        Ok(String::from_utf8_lossy(&bytes).into_owned())
    }

    #[test]
    fn spaces_punctuation_and_special_tokens_open_words() {
        let (words, tokens) =
            split_to_word_tokens(&[0, 1, 2, 3, 7], 7, "en", WordSpacing::Attached, decode).unwrap();
        assert_eq!(words, [" Hello", ",", " world", ""]);
        assert_eq!(tokens, [vec![0], vec![1], vec![2, 3], vec![7]]);
    }

    #[test]
    fn a_character_split_over_tokens_stays_whole() {
        let (words, tokens) =
            split_to_word_tokens(&[2, 4, 5, 7], 7, "en", WordSpacing::Attached, decode).unwrap();
        assert_eq!(words, [" woré", ""]);
        assert_eq!(tokens, [vec![2, 4, 5], vec![7]]);
        let (words, _) =
            split_to_word_tokens(&[2, 4, 5, 7], 7, "ja", WordSpacing::Attached, decode).unwrap();
        assert_eq!(words, [" wor", "é", ""]);
    }

    /// "so on, so" as CrisperWhisper writes it, every space its own token, then the end token
    /// (11: the ids below it are text).
    const PAUSED: [u32; 7] = [9, 8, 10, 1, 8, 9, 11];

    #[test]
    fn a_bare_space_opens_a_word_and_so_does_the_piece_after_it_when_spaces_are_separate() {
        let (words, tokens) =
            split_to_word_tokens(&PAUSED, 11, "en", WordSpacing::Separate, decode).unwrap();
        assert_eq!(words, ["so", " ", "on", ",", " ", "so", ""]);
        assert_eq!(tokens.concat(), PAUSED);
        // faster-whisper's rule glues the piece to the space before it, pause and all.
        let (attached, _) =
            split_to_word_tokens(&PAUSED, 11, "en", WordSpacing::Attached, decode).unwrap();
        assert_eq!(attached, ["so", " on", ",", " so", ""]);
    }

    #[test]
    fn pauses_are_dropped_and_their_space_goes_to_the_next_word() {
        let (words, _) =
            split_to_word_tokens(&PAUSED, 11, "en", WordSpacing::Separate, decode).unwrap();
        assert_eq!(join_pauses(words, |w| w), ["so", " on", ",", " so", ""]);
        let trailing = vec!["a".to_owned(), " ".to_owned()];
        assert_eq!(join_pauses(trailing, |w| w), ["a"]);
    }

    #[test]
    fn spacing_is_read_from_the_vocabulary() {
        let vocab =
            |tokens: &[&str]| -> Vec<String> { tokens.iter().map(|t| (*t).to_owned()).collect() };
        let crisper = vocab(&["so", "\u{120}", "on"]);
        assert_eq!(WordSpacing::of_vocab(&crisper), WordSpacing::Separate);
        let openai = vocab(&["so", "\u{120}", "\u{120}on"]);
        assert_eq!(WordSpacing::of_vocab(&openai), WordSpacing::Attached);
        assert_eq!(
            WordSpacing::of_vocab(&vocab(&["so"])),
            WordSpacing::Attached
        );
    }

    #[test]
    fn strip_matches_python() {
        assert_eq!(py_strip(" ,\u{1c}"), ",");
        assert_eq!(py_strip("\u{a0}x "), "x");
        // `in string.punctuation` is a substring test.
        assert!(PUNCTUATION.contains(py_strip(" ()")));
        assert!(PUNCTUATION.contains(py_strip(" ")));
        assert!(!PUNCTUATION.contains(".,"));
    }
}
