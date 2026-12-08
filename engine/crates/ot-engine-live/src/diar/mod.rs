//! Online diarization of live sessions (L4-C; Wave 4 plan section 9, prior-art plan section
//! 2.5): diart's method (`ot-diart`) on speakrs' segmentation and embedding models, so live
//! speakers get generic numbers within about a second and their running centroids feed the
//! voiceprint matcher.
//!
//! | Module | Concern |
//! |---|---|
//! | [`models`] | The two model calls of a tick, as a trait the server implements over speakrs |
//! | `stream` | One session's windows, their audio, and diart's clustering, aggregation and labels |
//! | [`online`] | The tick task: one segmentation call and one embedding call for all sessions |
//! | `consolidate` | The optional periodic re-clustering that joins split speakers (`speaker_relabel`) |
//!
//! Consolidation is off unless `[live.diar] consolidation` is on (its default waits for the
//! online DER and label-stability measurement on AMI dev); the batch pass at session end replaces
//! the live labels either way.

mod consolidate;
pub mod models;
pub mod online;
mod stream;

/// diart's clustering thresholds and speaker cap, as [`OnlineSettings`] takes them.
pub use ot_diart::ClusterConfig;

pub use consolidate::ConsolidationSettings;

pub use models::{LiveDiarModels, LocalSegmentation, MaskRequest};
pub use online::{OnlineDiarizer, OnlineSettings};
