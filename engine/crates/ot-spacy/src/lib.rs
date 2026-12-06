//! spaCy `en_core_web_sm` 3.8.0 in Rust, on the CPU (`ot-spacy`, v0.8.0 lanes RF-S1 and RF-S3).
//!
//! Plan: `docs/design/v080_rust_full_pipeline_plan.md` §4. Owner rule 2: spaCy is kept, it runs
//! here with **exact** parity against Python spaCy 3.8.18, and there is no Python fallback. This
//! crate reads the original package files (no Python export) and reproduces what spaCy computes
//! before any model runs:
//!
//! - [`strings`]: `StringStore` ids (MurmurHash64A seed 1, reserved symbol ids).
//! - [`lexeme`] and [`attrs`]: the lexeme getters (LOWER, NORM, PREFIX, SUFFIX, SHAPE, IS_SPACE,
//!   IS_PUNCT, IS_STOP, LIKE_NUM) and their attribute ids.
//! - [`unicode`]: CPython's Unicode predicates and `str.lower`, from recorded tables.

#![forbid(unsafe_code)]

pub mod attrs;
pub mod lexeme;
pub mod strings;
pub mod unicode;

pub use attrs::Attr;

/// Everything that can fail while reading spaCy's data.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// A JSON file did not decode.
    #[error("decoding JSON {path}: {source}")]
    Json {
        /// The path within the package.
        path: String,
        /// The cause.
        source: serde_json::Error,
    },
}
