//! The lexical tools: Snowball stems, stopword lists and NLTK's word tokens, in Rust.
//!
//! This is what the backend took from NLTK (3.10.4) while it ran in Python: `SnowballStemmer`
//! (search highlighting, the ingest digests), the `stopwords` corpus (topic extraction, the
//! digests, keyphrases) and `word_tokenize`.
//!
//! - **Stems** come from the `rust-stemmers` Snowball port (docs.rs/rust-stemmers/1.2.0,
//!   `Stemmer::create(Algorithm)`, `Stemmer::stem`), by the language's English name, as NLTK
//!   names them. A word is lowercased first, as every NLTK Snowball stemmer does.
//! - **Stopword lists** are NLTK's corpus files, embedded byte for byte
//!   (`stopwords/README.md` has the source and licence). A list is NLTK's `words()`: the file's
//!   lines, blank ones dropped.
//! - **Word tokens** are Punkt's English sentences (`ot-engine-assemble`) cut by the Treebank
//!   rules of the private `ptb` module, NLTK's `word_tokenize`.
//!
//! Every output is held equal to NLTK's by `tests/lexical_goldens.rs`.

mod ptb;

use std::collections::BTreeMap;
use std::path::Path;

use ot_engine_assemble::{PunktError, PunktTokenizer};
use ot_engine_core::{EngineError, UserMessage};
use rust_stemmers::{Algorithm, Stemmer};

pub use ptb::Treebank;

use crate::backend::Lexical;
use crate::offsets::CodePointIndex;

/// The revision of the stemmer, the lists and the tokenizer.
pub(crate) const LEXICAL_REVISION: &str =
    "rust-stemmers-1.2.0+nltk-stopwords-3.10.4+nltk-word_tokenize-3.10.4";

/// NLTK's stopword files by corpus name.
const STOPWORDS: &[(&str, &str)] = &[
    ("albanian", include_str!("stopwords/albanian.txt")),
    ("arabic", include_str!("stopwords/arabic.txt")),
    ("azerbaijani", include_str!("stopwords/azerbaijani.txt")),
    ("basque", include_str!("stopwords/basque.txt")),
    ("belarusian", include_str!("stopwords/belarusian.txt")),
    ("bengali", include_str!("stopwords/bengali.txt")),
    ("catalan", include_str!("stopwords/catalan.txt")),
    ("chinese", include_str!("stopwords/chinese.txt")),
    ("danish", include_str!("stopwords/danish.txt")),
    ("dutch", include_str!("stopwords/dutch.txt")),
    ("english", include_str!("stopwords/english.txt")),
    ("finnish", include_str!("stopwords/finnish.txt")),
    ("french", include_str!("stopwords/french.txt")),
    ("german", include_str!("stopwords/german.txt")),
    ("greek", include_str!("stopwords/greek.txt")),
    ("hebrew", include_str!("stopwords/hebrew.txt")),
    ("hinglish", include_str!("stopwords/hinglish.txt")),
    ("hungarian", include_str!("stopwords/hungarian.txt")),
    ("indonesian", include_str!("stopwords/indonesian.txt")),
    ("italian", include_str!("stopwords/italian.txt")),
    ("kazakh", include_str!("stopwords/kazakh.txt")),
    ("nepali", include_str!("stopwords/nepali.txt")),
    ("norwegian", include_str!("stopwords/norwegian.txt")),
    ("portuguese", include_str!("stopwords/portuguese.txt")),
    ("romanian", include_str!("stopwords/romanian.txt")),
    ("russian", include_str!("stopwords/russian.txt")),
    ("slovene", include_str!("stopwords/slovene.txt")),
    ("spanish", include_str!("stopwords/spanish.txt")),
    ("swedish", include_str!("stopwords/swedish.txt")),
    ("tajik", include_str!("stopwords/tajik.txt")),
    ("tamil", include_str!("stopwords/tamil.txt")),
    ("turkish", include_str!("stopwords/turkish.txt")),
    ("uzbek", include_str!("stopwords/uzbek.txt")),
];

/// Snowball languages by the name NLTK's `SnowballStemmer` takes.
const STEMMERS: &[(&str, Algorithm)] = &[
    ("arabic", Algorithm::Arabic),
    ("danish", Algorithm::Danish),
    ("dutch", Algorithm::Dutch),
    ("english", Algorithm::English),
    ("finnish", Algorithm::Finnish),
    ("french", Algorithm::French),
    ("german", Algorithm::German),
    ("hungarian", Algorithm::Hungarian),
    ("italian", Algorithm::Italian),
    ("norwegian", Algorithm::Norwegian),
    ("portuguese", Algorithm::Portuguese),
    ("romanian", Algorithm::Romanian),
    ("russian", Algorithm::Russian),
    ("spanish", Algorithm::Spanish),
    ("swedish", Algorithm::Swedish),
];

/// Why the lexical tools did not load.
#[derive(Debug, thiserror::Error)]
pub enum LexicalError {
    /// The English Punkt model.
    #[error("Punkt: {0}")]
    Punkt(#[from] PunktError),
    /// A Treebank rule that does not compile.
    #[error("Treebank rule: {0}")]
    Rule(#[from] fancy_regex::Error),
}

/// Stems, stopword lists and word tokens.
pub struct NltkLexical {
    treebank: Treebank,
    stemmers: BTreeMap<&'static str, Stemmer>,
    english_sentences: PunktTokenizer,
}

impl std::fmt::Debug for NltkLexical {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("NltkLexical")
            .field("stemmers", &self.stemmers.len())
            .finish_non_exhaustive()
    }
}

impl NltkLexical {
    /// The tools, with the English `punkt_tab` model under `punkt_root` (NLTK's
    /// `tokenizers/punkt_tab`) for the sentences `word_tokenize` cuts first.
    ///
    /// # Errors
    ///
    /// [`LexicalError`] when the English model is missing a file or is malformed.
    pub fn load(punkt_root: &Path) -> Result<Self, LexicalError> {
        Ok(Self {
            treebank: Treebank::new()?,
            stemmers: STEMMERS
                .iter()
                .map(|(name, algorithm)| (*name, Stemmer::create(*algorithm)))
                .collect(),
            english_sentences: PunktTokenizer::from_dir(&punkt_root.join("english"))?,
        })
    }
}

fn invalid(message: String) -> EngineError {
    EngineError::InvalidArgument(UserMessage(message))
}

/// What NLTK does to a word before its Snowball stemmer sees it: lowercase it; the English
/// stemmer reads the right single quotation mark as an apostrophe and the Russian one reads
/// `ё` as `е` (both are in the Snowball 2 algorithms, newer than `rust-stemmers`' English and
/// Russian).
fn normalize(language: &str, word: &str) -> String {
    let lower = word.to_lowercase();
    match language {
        "english" => lower.replace('\u{2019}', "'"),
        "russian" => lower.replace('ё', "е"),
        _ => lower,
    }
}

impl Lexical for NltkLexical {
    fn revision(&self) -> &str {
        LEXICAL_REVISION
    }

    fn stem(&self, language: &str, words: &[String]) -> Result<Vec<String>, EngineError> {
        let stemmer = self
            .stemmers
            .get(language)
            .ok_or_else(|| invalid(format!("no Snowball stemmer for {language:?}")))?;
        Ok(words
            .iter()
            .map(|w| stemmer.stem(&normalize(language, w)).into_owned())
            .collect())
    }

    fn stopwords(&self, language: &str) -> Result<Vec<String>, EngineError> {
        let (_, raw) = STOPWORDS
            .iter()
            .find(|(name, _)| *name == language)
            .ok_or_else(|| invalid(format!("no stopword list for {language:?}")))?;
        Ok(raw
            .lines()
            .filter(|l| !l.trim().is_empty())
            .map(str::to_owned)
            .collect())
    }

    fn word_tokens(&self, texts: &[String]) -> Result<Vec<Vec<String>>, EngineError> {
        texts
            .iter()
            .map(|text| {
                let index = CodePointIndex::new(text);
                let mut tokens = Vec::new();
                for (start, end) in self.english_sentences.span_tokenize(text) {
                    let (Some(from), Some(to)) = (index.byte(start), index.byte(end)) else {
                        return Err(EngineError::Internal(
                            "Punkt returned a span outside its text".into(),
                        ));
                    };
                    tokens.extend(
                        self.treebank
                            .tokens(&text[from..to])
                            .map_err(|e| EngineError::Internal(format!("word tokens: {e}")))?,
                    );
                }
                Ok(tokens)
            })
            .collect()
    }
}
