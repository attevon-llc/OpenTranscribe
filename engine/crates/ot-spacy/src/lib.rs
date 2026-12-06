//! spaCy `en_core_web_sm` 3.8.0 in Rust, on the CPU (`ot-spacy`, v0.8.0 lanes RF-S1 and RF-S3).
//!
//! Plan: `docs/design/v080_rust_full_pipeline_plan.md` §4. Owner rule 2: spaCy is kept, it runs
//! here with **exact** parity against Python spaCy 3.8.18, and there is no Python fallback. The
//! package reader, string ids, lexeme attributes and tokenizer land in the next commits.

#![forbid(unsafe_code)]
