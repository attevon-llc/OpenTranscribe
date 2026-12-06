//! `Tokenizer.split_to_word_tokens` (`faster_whisper/tokenizer.py:150-212` at v1.2.1): the
//! words word timestamps group tokens by.
//!
//! The split only needs `decode_with_timestamps` of token runs, so it takes that as a function
//! and stays free of any tokenizer library; the caller passes the model's tokenizer (the
//! `tokenizers` crate on `tokenizer.json`, the library faster-whisper calls), decoding with
//! special tokens skipped and timestamp tokens written as `<|1.24|>`.

use super::py_strip;

/// Languages written without spaces, where words split at every whole character.
const NO_SPACE_LANGUAGES: [&str; 6] = ["zh", "ja", "th", "lo", "my", "yue"];

/// Python's `string.punctuation`.
const PUNCTUATION: &str = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~";

/// Words and their tokens.
pub type WordSplit = (Vec<String>, Vec<Vec<u32>>);

/// `split_to_word_tokens`: `tokens` (text tokens and `<|endoftext|>`) as words of the language
/// `language`, through `decode` (`decode_with_timestamps`); ids at or above `eot` are special.
///
/// # Errors
///
/// What `decode` returns.
pub fn split_to_word_tokens<E>(
    tokens: &[u32],
    eot: u32,
    language: &str,
    mut decode: impl FnMut(&[u32]) -> Result<String, E>,
) -> Result<WordSplit, E> {
    if NO_SPACE_LANGUAGES.contains(&language) {
        split_tokens_on_unicode(tokens, &mut decode)
    } else {
        split_tokens_on_spaces(tokens, eot, &mut decode)
    }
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
/// a special token or punctuation.
fn split_tokens_on_spaces<E>(
    tokens: &[u32],
    eot: u32,
    decode: &mut impl FnMut(&[u32]) -> Result<String, E>,
) -> Result<WordSplit, E> {
    let (subwords, subword_tokens) = split_tokens_on_unicode(tokens, decode)?;
    let (mut words, mut word_tokens): WordSplit = (Vec::new(), Vec::new());
    for (subword, toks) in subwords.into_iter().zip(subword_tokens) {
        let special = toks.first().is_some_and(|&t| t >= eot);
        let with_space = subword.starts_with(' ');
        let punctuation = PUNCTUATION.contains(py_strip(&subword));
        match (words.last_mut(), word_tokens.last_mut()) {
            (Some(w), Some(wt)) if !(special || with_space || punctuation) => {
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
                _ => b"",
            });
        }
        Ok(String::from_utf8_lossy(&bytes).into_owned())
    }

    #[test]
    fn spaces_punctuation_and_special_tokens_open_words() {
        let (words, tokens) = split_to_word_tokens(&[0, 1, 2, 3, 7], 7, "en", decode).unwrap();
        assert_eq!(words, [" Hello", ",", " world", ""]);
        assert_eq!(tokens, [vec![0], vec![1], vec![2, 3], vec![7]]);
    }

    #[test]
    fn a_character_split_over_tokens_stays_whole() {
        let (words, tokens) = split_to_word_tokens(&[2, 4, 5, 7], 7, "en", decode).unwrap();
        assert_eq!(words, [" woré", ""]);
        assert_eq!(tokens, [vec![2, 4, 5], vec![7]]);
        let (words, _) = split_to_word_tokens(&[2, 4, 5, 7], 7, "ja", decode).unwrap();
        assert_eq!(words, [" wor", "é", ""]);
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
