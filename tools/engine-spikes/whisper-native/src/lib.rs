//! S11, the native Whisper spike (Wave 0 lane L0-H, owner ruling D14)
//!
//! Whisper large-v3 and large-v3-turbo in FP16 on cudakit, following the scriptrs / speakrs
//! structure with kernels ported from hayatree/mimizuku (`0a0aced`, Apache-2.0 OR MIT; see
//! `NOTICE`), decoding the same VAD windows faster-whisper's `BatchedInferencePipeline`
//! decodes and timing words with alignment-head DTW and faster-whisper's word rules.
//!
//! The host modules build and test without a GPU. The device path is behind the `cuda`
//! feature and runs only in the coordinator's M0-N measurement leg.
//!
//! - [`config`], [`manifest`], [`layout`], [`export`]: checkpoints to exported model dirs
//! - [`tokenizer`]: prompts, suppressed tokens and the word split, as faster-whisper does
//! - [`mel`]: the log-mel front end's constants and a CPU reference
//! - [`windows`]: faster-whisper's VAD windows as dumped by `py/fw_windows.py`
//! - [`timing`]: CTranslate2's alignment post-processing and DTW
//! - [`words`]: faster-whisper's word assembly over the alignment
//! - `gpu` (feature `cuda`): weights, kernels, encoder, decoder and the pipeline
#![cfg_attr(not(feature = "cuda"), forbid(unsafe_code))]

pub mod config;
pub mod error;
pub mod export;
pub mod layout;
pub mod manifest;
pub mod tokenizer;

pub use error::{Error, Result};
#[cfg(feature = "cuda")]
pub mod gpu;
pub mod mel;
pub mod timing;
pub mod windows;
pub mod words;
