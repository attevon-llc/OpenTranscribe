//! diart's online speaker diarization, ported to Rust (`ot-diart`, v0.8.0 lane L4-C1).
//!
//! Plan: the live transcription prior-art notes section 2.5 and the v0.8.0 live transcription design notes
//! section 9. Reference: <https://github.com/juanmc2005/diart> at commit
//! `392d53a1b0cd67701ecc20b683bb10614df2f7fc` (MIT, Copyright (c) 2021 Universite Paris-Saclay and
//! CNRS; the notice is in the repository `NOTICE`), files `blocks/clustering.py`, `mapping.py`,
//! `blocks/aggregation.py`, `blocks/utils.py` (`Binarize`) and the loop of `blocks/diarization.py`.
//! The pins and file hashes live in `scripts/live_goldens/refs.toml`; `tests/parity.rs` compares
//! this port with goldens that the reference code writes.
//!
//! This crate has no model, no audio and no engine crate: it takes one window's local
//! segmentation and embeddings and returns who spoke when. The live engine feeds it from speakrs'
//! segmentation and embedding models.
//!
//! - [`cluster`]: constrained incremental clustering (`OnlineSpeakerClustering`).
//! - [`aggregate`], [`window`]: Hamming delayed aggregation on pyannote's sliding-window crop.
//! - [`mod@binarize`]: frame scores to speaker pieces.
//! - [`online`]: the per-tick loop that chains them.
//! - [`labels`]: generic speaker numbers and turns for the protocol events.
//!
//! # Deviations from the reference
//!
//! | Deviation | Reason | Switch |
//! |---|---|---|
//! | Assignment by `pathfinding`'s Hungarian algorithm on integer costs (1e-12 resolution, an integer sentinel for masked pairs), not scipy's float solver | The parity inputs avoid tied costs, so both find the same optimum; a tie within 1e-12 may resolve differently | none |
//! | A non-finite cosine distance is a masked pair | scipy raises on NaN; a zero-norm centre must not abort a live session | none |
//! | `max_speakers` is optional and unbounded by default: the centre table grows with every new speaker, so any number of speakers is found (the owner's requirement); diart allocates 20 rows | The number of speakers in a meeting is not known in advance. With `Some(n)` the cap is diart's; the goldens run diart's `Some(20)` and one case with a cap far above the speakers heard | `ClusterConfig::max_speakers` |
//! | More local speakers than a set `max_speakers` is an error | diart indexes out of range | none |
//! | The embeddings come from speakrs' masked-embedding path, not diart's soft overlap weights (`gamma`, `beta`) | Live centroids then share one space with batch output and stored voiceprints (plan C-4, D-C1) | outside this crate: the caller supplies the embeddings, so the parity goldens start after the embedding step |
//! | Only the Hamming strategy, loose cropping and the `latency >= step` pipeline | The only configuration diart's pipeline builds for predictions | none |
//! | Two centres can be merged ([`OnlineClustering::merge`]) and two numbers joined ([`Labeller::relabel`]); a merged-away centre is never assigned again | Live consolidation repairs a speaker the online clustering split in two; diart never changes a centre after the fact | only called by the live engine's consolidation, which is off by default; without a merge every output equals diart's |

#![forbid(unsafe_code)]

pub mod aggregate;
pub mod binarize;
pub mod cluster;
mod error;
mod frames;
pub mod labels;
pub mod online;
mod speaker_map;
pub mod window;

pub use aggregate::{Aggregated, DelayedAggregation};
pub use binarize::{Piece, binarize};
pub use cluster::{ClusterConfig, LocalMap, OnlineClustering};
pub use error::DiartError;
pub use frames::{Embeddings, Scores, Segmentation};
pub use labels::{Centroid, LabelEvent, Labeller};
pub use online::{DiarizerConfig, OnlineDiarizer, TickOutput};
pub use window::{Buffer, Segment, SlidingWindow};
