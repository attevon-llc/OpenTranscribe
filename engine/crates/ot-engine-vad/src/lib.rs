//! Voice activity detection for the engine: a Silero scan over a job's PCM, block by block as
//! the spool grows, giving one speech probability per 512 samples and, from those, speech
//! regions (Wave 2 plan section 4, L2-0).
//!
//! Both ASR families read the same probability stream: Whisper's planner applies
//! faster-whisper's own window rules to it, Parakeet's planner cuts slices at silences, and
//! Wave 4's endpointing reads the regions. Everything here runs on the CPU.

#![forbid(unsafe_code)]

pub mod frames;

pub use frames::{FRAME_SAMPLES, SAMPLE_RATE, VadFrames};
