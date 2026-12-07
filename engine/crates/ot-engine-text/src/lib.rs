//! The engine's `Text` service glue (v0.8.0 full Rust pipeline plan, sections 3.3 and 3.4).
//!
//! Text classification, reranking, embeddings, span NER, PII detection and sentence splitting
//! behind one contract. The model backends sit behind the traits of [`backend`] (the device
//! encoders of `ot-encoder`, the CPU spaCy and Presidio ports, wired by RF-T2); this crate owns
//! what every backend shares:
//!
//! - [`limits`]: at most 64 texts of at most 2,000 code points per call (`Sentences`: 1,000,000);
//! - [`roles`]: which capabilities one process serves, so the same binary runs all in one on a
//!   single GPU (`text.roles = ["all"]`) or as separately scaled roles (`["text.embed"]`);
//! - [`lane`]: per role, a bounded class queue (interactive, bulk, backfill) and workers;
//!   a full class is `RESOURCE_EXHAUSTED` with a retry hint;
//! - [`service`]: the served roles and every capability's call path, with the checks every
//!   request and backend reply goes through;
//! - [`tokenize`]: the pinned `tokenizers` crate, called as Python's fast tokenizers are;
//! - [`offsets`]: UTF-8 byte to code point offsets for span producers;
//! - [`gliner`]: GLiNER-PII's `predict_entities` on `ot-encoder`'s span model, a
//!   [`backend::SpanNer`] (and through [`native::pii`] Presidio's GLiNER model).
//!
//! - [`native`]: the real backends (RF-T2): the encoders through the model registry and the
//!   VRAM governor, spaCy, the Presidio port, Punkt.
//!
//! Fake backends for tests are in `fake` (feature `test-fakes`).

#![forbid(unsafe_code)]

pub mod backend;
mod checks;
pub mod error;
#[cfg(feature = "test-fakes")]
pub mod fake;
pub mod gliner;
pub mod lane;
pub mod limits;
pub mod native;
pub mod offsets;
pub mod roles;
pub mod service;
pub mod tokenize;

pub use backend::{
    Backends, Classifier, CodePointRange, Embedder, EmbedderInfo, Embeddings, LabelScores, Lexical,
    ModelInfo, NerOptions, PiiDetector, Reranker, SentenceSplitter, SpanNer, TextSpan,
};
pub use error::TextError;
pub use lane::{AudioBacklog, LaneConfig, NoAudio};
pub use limits::{MAX_CODE_POINTS, MAX_DOCUMENT_CODE_POINTS, MAX_TEXTS, MAX_WORDS};
pub use offsets::CodePointIndex;
pub use roles::{MissingRoles, Role, RoleSelection};
pub use service::{Admit, Revised, TextService};
pub use tokenize::{Encoded, TextTokenizer, TokenizeError, TokenizerOptions};
