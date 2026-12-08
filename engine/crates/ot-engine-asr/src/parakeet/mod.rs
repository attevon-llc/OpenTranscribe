//! The Parakeet TDT family on scriptrs' native CUDA kernels (Wave 2 plan section 10).
//!
//! One loaded model serves every job on its GPU. The pure parts (always built):
//!
//! - [`words`]: tokens to words and segments.
//! - [`slices`]: the slice planner.
//! - [`config`]: the profile mapping and its checks.
//!
//! The backend (feature `parakeet-backend`):
//!
//! - `scheduler`: the seam to scriptrs' scheduler, faked in tests.
//! - `rotation`: fairness between jobs, per-job backlogs and caps.
//! - `exec`: the executor on L2-C's model runner and the waiter threads.
//! - `backend`: `ParakeetBackend` over L2-C's registry.
//!
//! And scriptrs itself (feature `parakeet`, U1 patch): `scriptrs_glue`.
//!
//! **Why the runner has `max_batch = 1`.** scriptrs' scheduler already is the dynamic batcher of
//! the model: it cuts every slice into 30 s windows and encodes the windows of all slices
//! together. A second batcher in front of it would only add a delay. What L2-C's runner adds is
//! the order: class, backfill share, round-robin over the fairness key, FIFO inside a key.

pub mod config;
pub mod slices;
pub mod words;

#[cfg(feature = "parakeet-backend")]
pub mod backend;
#[cfg(feature = "parakeet-backend")]
pub mod exec;
#[cfg(feature = "parakeet-backend")]
pub mod rotation;
#[cfg(feature = "parakeet-backend")]
pub mod scheduler;

#[cfg(feature = "parakeet-backend")]
pub use backend::{ParakeetBackend, ParakeetDeps};

#[cfg(feature = "parakeet")]
pub mod scriptrs_glue;
