//! The media child: the ffmpeg CLI in the sandbox, as one reusable runner (decision record DR-4).
//!
//! Callers never pass ffmpeg arguments as strings: a typed [`args::Recipe`] says what to run
//! (decode one audio stream to PCM, one thumbnail, one playback rendition, a redacted copy), and the
//! [`runner::Runner`] supplies the input (a pipe the engine feeds from the source, or a capped
//! scratch copy for a container that needs seeking), the output (stdout, or one file of a bounded
//! size), the sandbox, the limits, a concurrency slot and the end of the child. The child has no
//! network: the engine reads the source and hands it the bytes.
//!
//! [`decode::FfmpegDecoder`] is the audio decoder built on it; thumbnails and renditions use the
//! runner directly.

pub mod args;
pub mod decode;
pub mod ffprobe;
pub mod input;
pub mod log;
pub mod media;
pub mod redact;
pub mod runner;
pub mod verify;
