//! Voice activity detection for the engine: a Silero scan over a job's PCM, block by block as
//! the spool grows, giving one speech probability per 512 samples ([`VadFrames`]) and, from
//! those, speech regions ([`regions()`]) (Wave 2 plan section 4, L2-0).
//!
//! Both ASR families read the same probability stream: Whisper's planner applies
//! faster-whisper's own window rules to it, Parakeet's planner cuts slices at silences, and
//! Wave 4's endpointing reads the regions. Everything here runs on the CPU, on a blocking pool.
//!
//! # The VAD implementation decision (Wave 2 plan section 4.3, Wave 1 plan section 22)
//!
//! 1. scriptrs 0.5.1 (the pinned tag) keeps its Silero scan `pub(crate)`
//!    (`src/long_form/vad.rs`), and the upstream proposal to expose it (U8) is not merged, so it
//!    cannot be wrapped.
//! 2. Therefore Silero **v6** runs on the CPU through ONNX Runtime (`ort`, loaded at run time)
//!    behind the feature `vad-ort`, which `ot-engine-server` turns on in every image. It is the
//!    model file faster-whisper 1.2.1 ships, so Whisper's windows can equal the baseline's. No
//!    maintained Silero crate runs that file (see the `silero` module); the session wrapper is ours.
//! 3. Adding the scan to the scriptrs fork would extend the ruled patch list (D6a, D16) and
//!    waits for the owner (plan section 23, Q1).
//!
//! The model file is not committed: it goes into the model volume, checked against
//! `silero::SILERO_V6_SHA256` at load.

#![forbid(unsafe_code)]

pub mod error;
pub mod frames;
pub mod model;
pub mod native;
pub mod regions;
pub mod scan;
#[cfg(feature = "vad-ort")]
pub mod silero;
#[cfg(feature = "test-fakes")]
pub mod testing;

pub use error::VadError;
pub use frames::{FRAME_SAMPLES, SAMPLE_RATE, VadFrames};
pub use model::VadModel;
pub use regions::{RegionParams, regions};
pub use scan::{DEFAULT_BLOCK_FRAMES, VadScan};
