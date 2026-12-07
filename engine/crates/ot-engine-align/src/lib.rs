//! Word timing by CTC forced alignment (lane RF-AL, `docs/design/v080_alignment_flag_plan.md`).
//!
//! Whisper's own word times (cross-attention DTW, `ot-whisper`'s `align`) are the engine's
//! default. When a job asks for it and a model is served for the transcript's language, this
//! crate re-times the words the WhisperX way: each segment, cut into chunks of at most a few
//! seconds ([`chunk`]), goes through a wav2vec2 CTC model (`ot-encoder`'s host reference or CUDA
//! path), and the words' characters ([`text`]) are Viterbi-aligned to its emissions ([`ctc`]).
//! A chunk that cannot be aligned keeps Whisper's times.
//!
//! Sources: WhisperX v3.8.6 `whisperx/alignment.py` (BSD-2-Clause), torchaudio 2.11.0
//! `forced_align` / `merge_tokens` (BSD-2-Clause), transformers 5.10.4 `Wav2Vec2ForCTC`
//! (Apache-2.0); `NOTICE` names them. No crate on crates.io does CTC forced alignment without
//! bringing a second model runtime (survey in the plan, section 3).

#![forbid(unsafe_code)]

pub mod aligner;
pub mod chunk;
pub mod ctc;
pub mod load;
pub mod text;

pub use aligner::{AlignError, AlignReport, AlignSegment, AlignWord, Aligner, MAX_CHUNK_SECONDS};
pub use load::{AlignDevice, AlignProvenance, device_bytes, load_aligner};
