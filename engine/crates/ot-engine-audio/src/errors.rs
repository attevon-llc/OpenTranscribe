//! Decode failures and the sentences users see for them.
//!
//! The texts are the ones the v0.7.0 Python path raises
//! (`backend/app/tasks/transcription/audio_processor.py`, `api/endpoints/files/audio_track.py`),
//! so a user sees the same message whichever path decoded the file. They live in one table, and
//! a test compares the table with the Python sources.

use crate::metrics::FailureReason;
use crate::source::FetchError;
use crate::spool::SpoolError;

/// Why a decode failed.
#[derive(Debug, thiserror::Error)]
pub enum DecodeError {
    /// A zero-length input.
    #[error("input is empty")]
    EmptyInput,
    /// The container has no audio stream.
    #[error("no audio stream")]
    NoAudioStream,
    /// The requested audio track does not exist.
    #[error("audio track {requested} does not exist")]
    TrackOutOfRange {
        /// The requested track.
        requested: u32,
    },
    /// The media is not a valid container or is damaged.
    #[error("corrupt or invalid media")]
    Corrupt,
    /// No demuxer or decoder for the format.
    #[error("unsupported format")]
    Unsupported,
    /// Encrypted or DRM-protected media.
    #[error("DRM-protected or encrypted media")]
    Drm,
    /// The decoder produced no samples.
    #[error("the decoder produced no audio")]
    ZeroDuration,
    /// The recording is longer than the sample cap.
    #[error("recording exceeds the sample cap")]
    TooLong,
    /// Reading the source failed.
    #[error("source: {0}")]
    Source(#[from] FetchError),
    /// Writing the spool failed.
    #[error("spool: {0}")]
    Spool(#[from] SpoolError),
    /// The child failed in a way that is not the media's fault.
    #[error("decoder child failed: {}", .0.as_str())]
    Child(FailureReason),
    /// The job was cancelled.
    #[error("cancelled")]
    Cancelled,
    /// The decode stopped without ending its stream (its task panicked, returned early or was
    /// dropped): what was read is not the whole recording.
    #[error("the decode stopped before the end of the recording")]
    Interrupted,
}

/// The engine's coarse error class for a decode failure.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ErrorClass {
    /// The user's file is at fault (maps to `INVALID_ARGUMENT`, the file goes to ERROR).
    InvalidMedia,
    /// The decode ran and failed (`audio_decode`).
    AudioDecode,
    /// The source could not be read in time or at all (infrastructure).
    Source,
    /// The job was cancelled.
    Cancelled,
}

/// The user-facing sentences. One table; `backend/tests/unit/transcription/test_engine_audio_error_texts.py` pins it.
pub mod text {
    /// A zero-length file.
    pub(crate) const EMPTY: &str = "This file is empty and contains no content to process.";
    /// No audio stream in a container.
    pub const NO_AUDIO: &str = "This video file does not contain any audio tracks. Please upload a video with audio or an audio file directly.";
    /// A damaged or non-media file.
    pub(crate) const CORRUPT: &str = "This file appears to be corrupted or is not a valid audio/video file. Please check the file and try uploading again.";
    /// A format nothing can decode.
    pub(crate) const UNSUPPORTED: &str = "This file format is not supported. Please convert to a common format like MP3, WAV, or MP4 and try again.";
    /// Encrypted media.
    pub(crate) const DRM: &str =
        "This file appears to be DRM-protected or encrypted and cannot be processed.";
    /// Nothing came out of the decoder.
    pub(crate) const NO_OUTPUT: &str =
        "Audio conversion produced no output - file may be corrupted or not contain valid audio";
    /// Anything else.
    pub(crate) const GENERIC: &str = "Unable to process this file as audio/video content. The file may be corrupted, password-protected, or in an unsupported format.";
    /// The start of the missing-track sentence; the track number follows.
    pub(crate) const NO_TRACK_PREFIX: &str = "This file has no audio track ";
}

impl DecodeError {
    /// The same error again, for a failure reported on two channels (a decode that fails before
    /// its probe: the probe and the block stream). Not `Clone` because `Spool` holds an
    /// `io::Error`, which is rebuilt from its kind and text. Exhaustive on purpose: a new variant
    /// must decide here how it is repeated.
    pub(crate) fn duplicate(&self) -> Self {
        match self {
            Self::EmptyInput => Self::EmptyInput,
            Self::NoAudioStream => Self::NoAudioStream,
            Self::TrackOutOfRange { requested } => Self::TrackOutOfRange {
                requested: *requested,
            },
            Self::Corrupt => Self::Corrupt,
            Self::Unsupported => Self::Unsupported,
            Self::Drm => Self::Drm,
            Self::ZeroDuration => Self::ZeroDuration,
            Self::TooLong => Self::TooLong,
            Self::Source(fetch) => Self::Source(fetch.clone()),
            Self::Spool(SpoolError::Io(e)) => {
                Self::Spool(SpoolError::Io(std::io::Error::new(e.kind(), e.to_string())))
            }
            Self::Spool(SpoolError::BudgetTimeout) => Self::Spool(SpoolError::BudgetTimeout),
            Self::Spool(SpoolError::TooLarge) => Self::Spool(SpoolError::TooLarge),
            Self::Child(reason) => Self::Child(*reason),
            Self::Cancelled => Self::Cancelled,
            Self::Interrupted => Self::Interrupted,
        }
    }

    /// The coarse class.
    pub(crate) fn class(&self) -> ErrorClass {
        match self {
            Self::EmptyInput
            | Self::NoAudioStream
            | Self::TrackOutOfRange { .. }
            | Self::Corrupt
            | Self::Unsupported
            | Self::Drm
            | Self::ZeroDuration
            | Self::TooLong => ErrorClass::InvalidMedia,
            Self::Child(_) | Self::Spool(_) | Self::Interrupted => ErrorClass::AudioDecode,
            Self::Source(_) => ErrorClass::Source,
            Self::Cancelled => ErrorClass::Cancelled,
        }
    }

    /// The sentence shown to the user, for the failures that are about their file.
    pub fn user_message(&self) -> String {
        match self {
            Self::EmptyInput => text::EMPTY.to_owned(),
            Self::NoAudioStream => text::NO_AUDIO.to_owned(),
            Self::TrackOutOfRange { requested } => format!("{}{requested}", text::NO_TRACK_PREFIX),
            Self::Corrupt => text::CORRUPT.to_owned(),
            Self::Unsupported => text::UNSUPPORTED.to_owned(),
            Self::Drm => text::DRM.to_owned(),
            Self::ZeroDuration => text::NO_OUTPUT.to_owned(),
            _ => text::GENERIC.to_owned(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn media_faults_are_invalid_media_and_infrastructure_faults_are_not() {
        assert_eq!(DecodeError::Corrupt.class(), ErrorClass::InvalidMedia);
        assert_eq!(
            DecodeError::Child(FailureReason::Exit).class(),
            ErrorClass::AudioDecode
        );
        assert_eq!(
            DecodeError::Source(FetchError::Timeout).class(),
            ErrorClass::Source
        );
        assert_eq!(
            DecodeError::TrackOutOfRange { requested: 3 }.user_message(),
            "This file has no audio track 3"
        );
    }
}
