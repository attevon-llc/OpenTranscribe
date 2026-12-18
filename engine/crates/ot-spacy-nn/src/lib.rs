//! The neural half of spaCy `en_core_web_sm` 3.8.0 on the CPU, with exact parity against
//! spaCy 3.8.18 / thinc 8.3.14 (v0.8.0 full Rust pipeline plan, section 4).
//!
//! The crate reads the package's own thinc model files and runs, in `f32` as thinc's
//! `NumpyOps` does: the two `Tok2Vec` chains (`MultiHashEmbed` + `MaxoutWindowEncoder`), the
//! tagger's softmax layer, the transition-based parser model, the arc-eager and BILUO transition
//! systems with spaCy's greedy loop, and `nonproj.deprojectivize`. Its input per document is the
//! per-token attribute hashes the tokenizer produces (`ot-spacy` supplies them); its output is
//! tags, heads, dependency labels, sentence starts and entities.
//!
//! It depends on no engine crate and on no CUDA crate (`tests/layering.rs` in
//! `ot-engine-server`): the models are small and sequential, so they run on the CPU (plan
//! section 3.1).

use std::path::PathBuf;

pub mod arc_eager;
pub mod greedy;
pub mod hash;
pub mod layers;
pub mod moves;
pub mod ner;
pub mod nonproj;
pub mod parser_model;
pub mod pipeline;
pub mod state;
pub mod tagger;
pub mod thinc_bytes;
pub mod tok2vec;

pub use pipeline::{Entity, NnDoc, NnPipeline};

/// Everything that can go wrong reading a model package or running it.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// A package file could not be read.
    #[error("{path}: {source}")]
    Io {
        /// The file.
        path: PathBuf,
        /// The underlying error.
        source: std::io::Error,
    },
    /// A thinc model file is not the msgpack layout `thinc.Model.to_bytes` writes.
    #[error("thinc model bytes: {0}")]
    ModelBytes(String),
    /// The model tree is not the architecture this crate ports (only `en_core_web_sm` 3.8.0's
    /// `Tok2Vec.v2`, `Tagger.v2` and `TransitionBasedParser.v2` shapes are supported).
    #[error("model structure: {0}")]
    Structure(String),
    /// A component's `cfg` or `moves` file could not be read.
    #[error("component config: {0}")]
    Config(String),
    /// A document's input does not fit the model.
    #[error("input: {0}")]
    Input(String),
}

/// The crate's result type.
pub(crate) type Result<T> = std::result::Result<T, Error>;

/// One token's attributes, as `Doc.to_array` gives them to thinc's `FeatureExtractor`: the
/// 64-bit `StringStore` hashes of NORM, PREFIX, SUFFIX and SHAPE, and the SPACY and IS_SPACE
/// flags (0 or 1).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct TokenFeatures {
    /// `hash64` of the token's NORM string.
    pub norm: u64,
    /// `hash64` of the PREFIX string (first character).
    pub prefix: u64,
    /// `hash64` of the SUFFIX string (last three characters).
    pub suffix: u64,
    /// `hash64` of the SHAPE string.
    pub shape: u64,
    /// The token is followed by a space (`Token.whitespace_` is not empty).
    pub spacy: bool,
    /// The token is whitespace (`Token.is_space`).
    pub is_space: bool,
}

/// The attribute columns a `MultiHashEmbed` may read, by spaCy attribute name.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Attr {
    /// `NORM`.
    Norm,
    /// `PREFIX`.
    Prefix,
    /// `SUFFIX`.
    Suffix,
    /// `SHAPE`.
    Shape,
    /// `SPACY`.
    Spacy,
    /// `IS_SPACE`.
    IsSpace,
}

impl Attr {
    /// The column for a spaCy attribute name, as `extract_features` stores it.
    ///
    /// # Errors
    /// [`Error::Structure`] for an attribute this crate does not supply.
    pub(crate) fn from_name(name: &str) -> Result<Self> {
        Ok(match name {
            "NORM" => Self::Norm,
            "PREFIX" => Self::Prefix,
            "SUFFIX" => Self::Suffix,
            "SHAPE" => Self::Shape,
            "SPACY" => Self::Spacy,
            "IS_SPACE" => Self::IsSpace,
            other => {
                return Err(Error::Structure(format!(
                    "extract_features reads {other}, which is not supplied"
                )));
            }
        })
    }

    /// The value `Doc.to_array` gives this column for a token.
    #[must_use]
    pub(crate) fn of(self, token: &TokenFeatures) -> u64 {
        match self {
            Self::Norm => token.norm,
            Self::Prefix => token.prefix,
            Self::Suffix => token.suffix,
            Self::Shape => token.shape,
            Self::Spacy => u64::from(token.spacy),
            Self::IsSpace => u64::from(token.is_space),
        }
    }
}
