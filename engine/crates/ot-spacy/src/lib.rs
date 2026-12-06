//! spaCy `en_core_web_sm` 3.8.0 in Rust, on the CPU (`ot-spacy`, v0.8.0 lanes RF-S1 and RF-S3).
//!
//! Plan: `docs/design/v080_rust_full_pipeline_plan.md` §4. Owner rule 2: spaCy is kept, it runs
//! here with **exact** parity against Python spaCy 3.8.18, and there is no Python fallback. This
//! crate reads the original package files (no Python export) and reproduces the tokenizer, the
//! rule components and, through `ot-spacy-nn`, the model components:
//!
//! - [`package`]: the package directory or pinned wheel; `meta.json`, `config.cfg`
//!   ([`config`]), the `tokenizer` file, the vocabulary tables, and every component's bytes for
//!   its reader (`ot-spacy-nn`, lane RF-S2).
//! - [`strings`]: `StringStore` ids (MurmurHash64A seed 1, reserved symbol ids).
//! - [`lexeme`] and [`attrs`]: the lexeme getters (LOWER, NORM, PREFIX, SUFFIX, SHAPE, IS_SPACE,
//!   IS_PUNCT, IS_STOP, LIKE_NUM) and their attribute ids.
//! - [`tokenizer`]: the rule-based tokenizer, special cases and the final matcher pass.
//! - [`regex_compat`]: Python `re` patterns on `fancy-regex` with Python's semantics.
//! - [`unicode`]: CPython's Unicode predicates and `str.lower`, from recorded tables.
//! - [`oracle`]: the token-table format the Python oracle writes.
//! - [`matcher`], [`attribute_ruler`] and [`morphology`]: the attribute ruler (RF-S3), with the
//!   token-pattern subset it uses and spaCy's normalized morphological analyses.
//! - [`lemmatizer`]: the English rule lemmatizer.
//! - [`language`]: the whole pipeline, `nlp(text)` and `nlp.pipe(texts)`, with the model
//!   components of `ot-spacy-nn` ([`Language`], [`Document`]).
//!
//! Parity is proven against `scripts/spacy_oracle/dump_tokens.py` in `tests/parity.rs` and,
//! for the whole pipeline, `scripts/spacy_oracle/dump_pipeline.py` in `tests/pipeline.rs`: the
//! committed in-house goldens, and opt-in tests over Earnings-21 and baseline-3 data kept
//! outside git and verified by sha256 (legs S-1 / P-n).

#![forbid(unsafe_code)]

pub mod annotation;
pub mod attribute_ruler;
pub mod attrs;
pub mod config;
pub mod language;
pub mod lemmatizer;
pub mod lexeme;
pub mod matcher;
pub mod morphology;
pub mod oracle;
pub mod package;
pub mod regex_compat;
pub mod strings;
pub mod tokenizer;
pub mod unicode;

pub use annotation::Annotation;
pub use attrs::Attr;
pub use language::{Document, Entity, Language};
pub use package::Package;
pub use tokenizer::{Doc, Token, Tokenizer};

/// Everything that can fail while loading the package or tokenizing.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// A file could not be read.
    #[error("reading {path}: {source}")]
    Io {
        /// The path.
        path: String,
        /// The cause.
        source: std::io::Error,
    },
    /// A JSON file did not decode.
    #[error("decoding JSON {path}: {source}")]
    Json {
        /// The path within the package.
        path: String,
        /// The cause.
        source: serde_json::Error,
    },
    /// A msgpack file did not decode.
    #[error("decoding msgpack {path}: {source}")]
    Msgpack {
        /// The path within the package.
        path: String,
        /// The cause.
        source: rmp_serde::decode::Error,
    },
    /// The wheel could not be read as a zip archive.
    #[error("reading wheel {path}: {source}")]
    Zip {
        /// The wheel path.
        path: String,
        /// The cause.
        source: zip::result::ZipError,
    },
    /// A file is missing or does not have the shape this model has.
    #[error("package file {path}: {detail}")]
    Package {
        /// The path within the package.
        path: String,
        /// What is wrong.
        detail: String,
    },
    /// `config.cfg` is outside the grammar thinc writes.
    #[error("config.cfg line {line}: {detail}")]
    Config {
        /// 1-based line, 0 when the problem is a lookup.
        line: usize,
        /// What is wrong.
        detail: String,
    },
    /// A Python pattern could not be translated or compiled, or hit its backtracking limit.
    #[error("regex {pattern:?}: {detail}")]
    Regex {
        /// The start of the Python source.
        pattern: String,
        /// What failed.
        detail: String,
    },
    /// A morphological analysis is not UD FEATS.
    #[error("morphology {feats:?}: {detail}")]
    Morph {
        /// The FEATS string.
        feats: String,
        /// What is wrong.
        detail: String,
    },
    /// An attribute-ruler rule is outside what this port supports, or does not apply.
    #[error("attribute ruler: {0}")]
    Pattern(String),
    /// The package's pipeline or component settings are not en_core_web_sm 3.8.0's.
    #[error("pipeline: {0}")]
    Pipeline(String),
    /// A model component failed to load (`ot-spacy-nn`).
    #[error("model: {0}")]
    Model(#[from] ot_spacy_nn::Error),
    /// The text is longer than `Language.max_length` (spaCy's E088).
    #[error("text of {length} characters exceeds max_length {max_length} (E088)")]
    TooLong {
        /// Length in code points.
        length: usize,
        /// The limit.
        max_length: usize,
    },
    /// The package is not en_core_web_sm 3.8.0.
    #[error("only en_core_web_sm 3.8.0 is supported, found {found}")]
    UnsupportedModel {
        /// `<lang>_<name>-<version>` of the package.
        found: String,
    },
}
