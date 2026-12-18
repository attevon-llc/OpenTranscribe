//! The Whisper family's host-side word timing, shared by every Whisper runtime: the CTranslate2
//! bridge and the native runtime `ot-whisper` produce an [`Alignment`] per window and hand it
//! here, so words are assembled by one module whatever decoded them.
//!
//! - `native` (feature `native`): the native Whisper backend on `ot-whisper`'s decode lane.
//! - [`plan`]: the batched pipeline's windows from the VAD stream (`get_speech_timestamps` with
//!   the 30 s maximum, then `collect_chunks`).
//! - [`post`]: v0.7.0's segment and word clean-up (`_collect_segments`).
//! - [`split`]: the tokenizer's word split (`split_to_word_tokens`).
//! - [`words`]: `find_alignment`'s grouping, `merge_punctuations` and `add_word_timestamps`.
//! - [`speech_map`]: speech-timeline times back to the file's (`restore_speech_timestamps`).
//!
//! Ported from faster-whisper 1.2.1 (MIT; `NOTICE`), the engine v0.7.0 runs.

#[cfg(feature = "native")]
pub mod native;
pub mod plan;
pub mod post;
pub mod speech_map;
pub mod split;
pub mod words;

pub use speech_map::SpeechTimestampsMap;
pub use split::{WordSpacing, WordSplit, join_pauses, split_to_word_tokens};
pub use words::{
    APPEND_PUNCTUATIONS, Alignment, PREPEND_PUNCTUATIONS, Subsegment, TimedWord, WindowSegments,
    WordTiming, add_word_timestamps, merge_punctuations, word_timings,
};

/// Python's `str.strip()`: `str.isspace` also counts the ASCII separators 0x1c..0x1f, which
/// Rust's `trim` does not. `ot_whisper::search::py_strip` is the same function, but `ot-whisper` is this
/// crate's dependency only with the `native` feature and this module builds without it.
pub(crate) fn py_strip(s: &str) -> &str {
    s.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
}
