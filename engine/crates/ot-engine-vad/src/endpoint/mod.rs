//! Shared endpointing for live sessions: where speech starts and ends, and when an utterance is
//! over (v0.8.0 live prior-art plan, section 2.2, lane L4-V).
//!
//! Two references, each ported faithfully and proven against its own output
//! (`scripts/live_goldens/`, pins in `refs.toml`):
//!
//! - [`VadIterator`]: Silero's `VADIterator` (snakers4/silero-vad, MIT), speech start and end with
//!   a positive and a negative threshold, a minimum silence and padding.
//! - [`Rules`]: sherpa-onnx's three endpoint rules (k2-fsa/sherpa-onnx, Apache-2.0): 2.4 s of
//!   silence even if nothing was decoded, 1.2 s after something was, and a 20 s utterance.
//!
//! [`Endpointer`] joins them with the pre-roll of whisper_streaming's voice activity controller
//! (ufal/whisper_streaming, MIT). Every live engine takes an `Endpointer`; none keeps a silence
//! timer of its own. No reference force-commits unagreed words in the middle of a window, so rule
//! 3 is the only backstop on a long utterance. The spike's energy gate is not ported.

pub mod config;
pub mod endpointer;
pub mod rules;
pub mod vad_iter;

pub use config::{EndpointConfig, EndpointError};
pub use endpointer::{Endpointer, Tick};
pub use rules::{Rule, RuleInput, Rules};
pub use vad_iter::{VadEvent, VadIterParams, VadIterator};
