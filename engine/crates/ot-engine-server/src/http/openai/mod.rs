//! The OpenAI-compatible routes: `POST /v1/embeddings` and TEI's `GET /info` ([`embeddings`]),
//! `POST /v1/audio/transcriptions` ([`transcriptions`]) and `GET /v1/models` ([`models`]), with
//! OpenAI's error object ([`errors`]) on every one of them.
//!
//! Docs: <https://platform.openai.com/docs/api-reference>.

pub mod embeddings;
pub mod errors;
pub mod formats;
pub mod models;
pub mod transcriptions;
