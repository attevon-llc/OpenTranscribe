//! Voice activity detection for the engine: a Silero scan over a job's PCM, block by block as
//! the spool grows, giving one speech probability per 512 samples ([`VadFrames`]) and, from
//! those, speech regions ([`regions()`]).
//!
//! Both ASR families read the same probability stream: Whisper's planner applies
//! faster-whisper's own window rules to it, Parakeet's planner cuts slices at silences, and
//! live sessions read it through the shared [`endpoint`] module. The scan runs on the CPU, on a
//! blocking pool, or with `[vad] device = "cuda"` on the card ([`silero::SileroCuda`]: the STFT
//! stays on the CPU, the encoder and the recurrence run on the device, the same probabilities to
//! within FP32 rounding).
//!
//! # The VAD implementation decision (superseded)
//!
//! 1. scriptrs 0.5.1 (the pinned tag) keeps its native Silero `pub(crate)`, behind its `cuda`
//!    feature, with an `unsafe` AVX path, and the upstream proposal to expose it is not
//!    merged, so it cannot be wrapped.
//! 2. Carrying a patch for it would extend the ruled patch list for one 700-line
//!    module, so [`silero`] ports its arithmetic (Apache-2.0, `NOTICE`) in safe Rust: Silero
//!    **v6** on the CPU, no ONNX Runtime and no runtime library to ship.
//! 3. The weights are the model file faster-whisper 1.2.1 ships (`silero_vad_v6.onnx`), read from
//!    its protobuf, so Whisper's windows equal the baseline's. The `silero-vad` 6.2.x weights that
//!    scriptrs and its safetensors repository carry differ in every layer and are not used.
//!
//! The model file is not committed: it goes into the model volume, checked against
//! `silero::SILERO_V6_SHA256` at load.

#![forbid(unsafe_code)]

pub mod endpoint;
pub mod error;
pub mod frames;
pub mod model;
pub mod regions;
pub mod scan;
pub mod silero;
#[cfg(feature = "test-fakes")]
pub mod testing;

pub use error::VadError;
pub use frames::{FRAME_SAMPLES, SAMPLE_RATE, VadFrames};
pub use model::VadModel;
pub use regions::{RegionParams, regions};
pub use scan::{DEFAULT_BLOCK_FRAMES, VadScan};
