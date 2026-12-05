//! Whisper's tokenizer as faster-whisper 1.2.1 drives it (`faster_whisper/tokenizer.py`)
//!
//! A port of the parts the batched pipeline uses: the special tokens, the prompt, the
//! suppressed-token list of `get_suppressed_tokens([-1])` (`transcribe.py`), decoding, and the
//! word split that word timestamps group tokens by. The BPE itself is the Hugging Face
//! `tokenizers` crate on the checkpoint's `tokenizer.json`, the library faster-whisper calls.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::error::{Error, Result};

/// Languages written without spaces, where words split at every whole character
/// (`Tokenizer.split_to_word_tokens`)
const NO_SPACE_LANGUAGES: [&str; 6] = ["zh", "ja", "th", "lo", "my", "yue"];

/// Python's `string.punctuation`
const PUNCTUATION: &str = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~";

/// Special token ids, as the manifest records them
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpecialTokens {
    /// `<|startoftranscript|>`
    pub sot: u32,
    /// `<|endoftext|>`; every id below it is text
    pub eot: u32,
    /// `<|notimestamps|>`; the first timestamp token follows it
    pub no_timestamps: u32,
    /// `<|nospeech|>`, or `<|nocaptions|>` in older vocabularies
    pub no_speech: u32,
    /// `<|startofprev|>`
    pub sot_prev: u32,
    /// `<|startoflm|>`
    pub sot_lm: u32,
    /// `<|transcribe|>`
    pub transcribe: u32,
    /// `<|translate|>`
    pub translate: u32,
    /// The token of a lone space, suppressed with `eot` at the first generated position
    pub blank: u32,
    /// Language code (`en`) and token, in vocabulary order; empty for English-only models
    pub languages: Vec<(String, u32)>,
}

impl SpecialTokens {
    /// The token of a language code
    pub fn language(&self, code: &str) -> Option<u32> {
        self.languages
            .iter()
            .find(|(c, _)| c == code)
            .map(|&(_, t)| t)
    }

    /// The code of a language token
    pub fn language_code(&self, token: u32) -> Option<&str> {
        self.languages
            .iter()
            .find(|&&(_, t)| t == token)
            .map(|(c, _)| c.as_str())
    }

    /// The first timestamp token
    pub fn timestamp_begin(&self) -> u32 {
        self.no_timestamps + 1
    }
}

/// The tokenizer plus its special tokens
pub struct WhisperTokenizer {
    inner: tokenizers::Tokenizer,
    special: SpecialTokens,
}

fn tok_err(e: impl std::fmt::Display) -> Error {
    Error::Tokenizer(e.to_string())
}

impl WhisperTokenizer {
    /// Loads `tokenizer.json`; `lang_to_id` is the generation config's (`<|en|>` to its
    /// token), empty for English-only models
    ///
    /// # Errors
    ///
    /// When the file does not load, a special token is missing, or a language token differs
    /// from the tokenizer's
    pub fn from_file(path: &Path, lang_to_id: &BTreeMap<String, u32>) -> Result<Self> {
        let inner = tokenizers::Tokenizer::from_file(path)
            .map_err(|e| Error::Tokenizer(format!("{}: {e}", path.display())))?;
        let id = |name: &str| {
            inner
                .token_to_id(name)
                .ok_or_else(|| Error::Tokenizer(format!("{}: no token {name}", path.display())))
        };
        let no_speech = id("<|nospeech|>").or_else(|_| id("<|nocaptions|>"))?;
        let eot = id("<|endoftext|>")?;
        let mut by_id = vec![];
        for (name, &token) in lang_to_id {
            if id(name)? != token {
                return Err(Error::Tokenizer(format!(
                    "{name} is {token} in the generation config but not in the tokenizer"
                )));
            }
            let code = name.trim_start_matches("<|").trim_end_matches("|>");
            by_id.push((token, code.to_string()));
        }
        by_id.sort_unstable();
        let languages = by_id.into_iter().map(|(i, c)| (c, i)).collect();
        let blank = *inner
            .encode(" ", false)
            .map_err(tok_err)?
            .get_ids()
            .first()
            .ok_or_else(|| Error::Tokenizer("\" \" encodes to nothing".into()))?;
        let special = SpecialTokens {
            sot: id("<|startoftranscript|>")?,
            eot,
            no_timestamps: id("<|notimestamps|>")?,
            no_speech,
            sot_prev: id("<|startofprev|>")?,
            sot_lm: id("<|startoflm|>")?,
            transcribe: id("<|transcribe|>")?,
            translate: id("<|translate|>")?,
            blank,
            languages,
        };
        Ok(Self { inner, special })
    }

    /// The special tokens
    pub fn special(&self) -> &SpecialTokens {
        &self.special
    }

    /// Text to ids without special tokens (`Tokenizer.encode`)
    ///
    /// # Errors
    ///
    /// When the tokenizer fails
    pub fn encode(&self, text: &str) -> Result<Vec<u32>> {
        Ok(self
            .inner
            .encode(text, false)
            .map_err(tok_err)?
            .get_ids()
            .to_vec())
    }

    /// Ids to text, dropping every id at or above `eot` (`Tokenizer.decode`)
    ///
    /// # Errors
    ///
    /// When the tokenizer fails
    pub fn decode(&self, tokens: &[u32]) -> Result<String> {
        let text: Vec<u32> = tokens
            .iter()
            .copied()
            .filter(|&t| t < self.special.eot)
            .collect();
        self.inner.decode(&text, true).map_err(tok_err)
    }

    /// Ids to text with timestamp tokens written as `<|1.24|>`
    /// (`Tokenizer.decode_with_timestamps`)
    ///
    /// # Errors
    ///
    /// When the tokenizer fails
    pub fn decode_with_timestamps(&self, tokens: &[u32]) -> Result<String> {
        let begin = self.special.timestamp_begin();
        let mut out = String::new();
        let mut run: Vec<u32> = vec![];
        for &t in tokens {
            if t >= begin {
                out.push_str(&self.inner.decode(&run, true).map_err(tok_err)?);
                run.clear();
                out.push_str(&format!("<|{:.2}|>", f64::from(t - begin) * 0.02));
            } else {
                run.push(t);
            }
        }
        out.push_str(&self.inner.decode(&run, true).map_err(tok_err)?);
        Ok(out)
    }

    /// The decoder prompt of the batched pipeline: `sot [language task] notimestamps`
    /// (`get_prompt` with no previous text, prefix or hotwords, `without_timestamps=True`)
    ///
    /// # Errors
    ///
    /// For an unknown language on a multilingual model
    pub fn prompt(&self, language: &str, translate: bool) -> Result<Vec<u32>> {
        let mut p = self.sot_sequence(language, translate)?;
        p.push(self.special.no_timestamps);
        Ok(p)
    }

    /// `sot [language task]` (`Tokenizer.sot_sequence`), the start sequence of the
    /// alignment pass
    ///
    /// # Errors
    ///
    /// For an unknown language on a multilingual model
    pub fn sot_sequence(&self, language: &str, translate: bool) -> Result<Vec<u32>> {
        let s = &self.special;
        if s.languages.is_empty() {
            return Ok(vec![s.sot]);
        }
        let lang = s
            .language(language)
            .ok_or_else(|| Error::invalid(format!("language {language:?} is not in the model")))?;
        let task = if translate { s.translate } else { s.transcribe };
        Ok(vec![s.sot, lang, task])
    }

    /// `Tokenizer.non_speech_tokens`: symbols that mark non-speech annotations, suppressed so
    /// the model does not write them
    ///
    /// # Errors
    ///
    /// When the tokenizer fails
    pub fn non_speech_tokens(&self) -> Result<Vec<u32>> {
        let mut symbols: Vec<String> = "\"#()*+/:;<=>@[\\]^_`{|}~「」『』"
            .chars()
            .map(String::from)
            .collect();
        symbols.extend(
            "<< >> <<< >>> -- --- -( -[ (' (\" (( )) ((( ))) [[ ]] {{ }} ♪♪ ♪♪♪"
                .split(' ')
                .map(String::from),
        );
        let miscellaneous: BTreeSet<char> = "♩♪♫♬♭♮♯".chars().collect();
        symbols.extend(miscellaneous.iter().map(|c| c.to_string()));
        let first = |text: &str| -> Result<u32> {
            self.encode(text)?
                .first()
                .copied()
                .ok_or_else(|| Error::Tokenizer(format!("{text:?} encodes to nothing")))
        };
        let mut result = BTreeSet::from([first(" -")?, first(" '")?]);
        for symbol in &symbols {
            let misc =
                symbol.chars().count() == 1 && symbol.chars().all(|c| miscellaneous.contains(&c));
            for text in [symbol.clone(), format!(" {symbol}")] {
                let tokens = self.encode(&text)?;
                if let Some(&t) = tokens.first()
                    && (tokens.len() == 1 || misc)
                {
                    result.insert(t);
                }
            }
        }
        Ok(result.into_iter().collect())
    }

    /// `get_suppressed_tokens(tokenizer, [-1])`: faster-whisper's default list
    ///
    /// # Errors
    ///
    /// When the tokenizer fails
    pub fn suppressed_tokens(&self) -> Result<Vec<u32>> {
        let s = &self.special;
        let mut all: BTreeSet<u32> = self.non_speech_tokens()?.into_iter().collect();
        all.extend([
            s.transcribe,
            s.translate,
            s.sot,
            s.sot_prev,
            s.sot_lm,
            s.no_speech,
        ]);
        Ok(all.into_iter().collect())
    }

    /// `split_to_word_tokens`: words and their tokens, for a language code
    ///
    /// # Errors
    ///
    /// When the tokenizer fails
    pub fn split_to_word_tokens(
        &self,
        tokens: &[u32],
        language: &str,
    ) -> Result<(Vec<String>, Vec<Vec<u32>>)> {
        if NO_SPACE_LANGUAGES.contains(&language) {
            self.split_tokens_on_unicode(tokens)
        } else {
            self.split_tokens_on_spaces(tokens)
        }
    }

    /// `split_tokens_on_unicode`: a word ends wherever the tokens so far decode to whole
    /// characters
    ///
    /// # Errors
    ///
    /// When the tokenizer fails
    pub fn split_tokens_on_unicode(&self, tokens: &[u32]) -> Result<(Vec<String>, Vec<Vec<u32>>)> {
        const REPLACEMENT: char = '\u{fffd}';
        let full: Vec<char> = self.decode_with_timestamps(tokens)?.chars().collect();
        let (mut words, mut word_tokens, mut current) = (vec![], vec![], vec![]);
        let mut offset = 0usize;
        for &t in tokens {
            current.push(t);
            let decoded = self.decode_with_timestamps(&current)?;
            // Python indexes code points, so positions count chars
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

    /// `split_tokens_on_spaces`: whole-character pieces joined into words that start with a
    /// space, a special token or punctuation
    ///
    /// # Errors
    ///
    /// When the tokenizer fails
    pub fn split_tokens_on_spaces(&self, tokens: &[u32]) -> Result<(Vec<String>, Vec<Vec<u32>>)> {
        let (subwords, subword_tokens) = self.split_tokens_on_unicode(tokens)?;
        let (mut words, mut word_tokens): (Vec<String>, Vec<Vec<u32>>) = (vec![], vec![]);
        for (subword, toks) in subwords.into_iter().zip(subword_tokens) {
            let special = toks.first().is_some_and(|&t| t >= self.special.eot);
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
}

/// Python's `str.strip()`: `str.isspace` also counts the ASCII separators 0x1c..0x1f, which
/// Rust's `trim` does not
pub(crate) fn py_strip(s: &str) -> &str {
    s.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strip_matches_python() {
        assert_eq!(py_strip(" ,\u{1c}"), ",");
        assert_eq!(py_strip("\u{a0}x "), "x");
        // substring semantics of `in string.punctuation`
        assert!(PUNCTUATION.contains(py_strip(" ()")));
        assert!(PUNCTUATION.contains(py_strip(" ")));
        assert!(!PUNCTUATION.contains(".,"));
    }

    #[derive(serde::Deserialize)]
    struct Split {
        language: String,
        tokens: Vec<u32>,
        words: Vec<String>,
        word_tokens: Vec<Vec<u32>>,
    }

    #[derive(serde::Deserialize)]
    struct FwFixture {
        suppress_tokens: Vec<u32>,
        sot_sequence_en: Vec<u32>,
        prompt_en: Vec<u32>,
        blank: u32,
        splits: Vec<Split>,
    }

    /// The large-v3 tokenizer named by `OT_WHISPER_TOKENIZER` (the same file
    /// `py/make_fixtures.py --tokenizer` read); the tokenizer is 2.4 MB, so it is not committed
    fn large_v3() -> (WhisperTokenizer, FwFixture) {
        let path = std::env::var_os("OT_WHISPER_TOKENIZER")
            .expect("set OT_WHISPER_TOKENIZER to a large-v3 tokenizer.json");
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures");
        let g: crate::config::HfGenerationConfig =
            crate::error::read_json(&root.join("hf/whisper-large-v3/generation_config.json"))
                .expect("generation config");
        let t = WhisperTokenizer::from_file(Path::new(&path), &g.lang_to_id).expect("tokenizer");
        let f = crate::error::read_json(&root.join("tokenizer_fw.json")).expect("fixture");
        (t, f)
    }

    #[test]
    #[ignore = "needs OT_WHISPER_TOKENIZER=<large-v3 tokenizer.json> (model cache)"]
    fn suppress_list_and_prompt_match_faster_whisper() {
        let (t, f) = large_v3();
        assert_eq!(t.suppressed_tokens().expect("suppress"), f.suppress_tokens);
        assert_eq!(t.sot_sequence("en", false).expect("sot"), f.sot_sequence_en);
        assert_eq!(t.prompt("en", false).expect("prompt"), f.prompt_en);
        assert_eq!(t.special().blank, f.blank);
        assert_eq!(
            t.special().languages.len(),
            100,
            "large-v3 has 100 languages"
        );
    }

    #[test]
    #[ignore = "needs OT_WHISPER_TOKENIZER=<large-v3 tokenizer.json> (model cache)"]
    fn word_split_matches_faster_whisper() {
        let (t, f) = large_v3();
        for s in &f.splits {
            let (w, wt) = t
                .split_to_word_tokens(&s.tokens, &s.language)
                .expect("split");
            assert_eq!((&w, &wt), (&s.words, &s.word_tokens), "{}", s.language);
        }
    }
}
