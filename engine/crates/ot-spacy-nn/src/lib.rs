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

pub mod thinc_bytes;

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
pub type Result<T> = std::result::Result<T, Error>;
