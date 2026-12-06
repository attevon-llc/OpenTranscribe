//! The decoder interface the engine codes against.
//!
//! A decoder turns a [`MediaSource`] into 16 kHz mono s16 blocks. The one implementation is the
//! sandboxed child ([`crate::session::ChildDecoder`]); stages and tests see only this trait.

use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::AudioSeconds;
use tokio::sync::{mpsc, oneshot};

use crate::errors::DecodeError;
use crate::source::MediaSource;
use crate::spool::PcmFormat;

/// Largest PCM block: one second at 16 kHz.
pub const MAX_BLOCK_SAMPLES: usize = 16_000;

/// Capacity of the block channel; a full channel stops the child (backpressure).
pub const BLOCK_CHANNEL_CAPACITY: usize = 4;

/// The container family, a label of `ot_engine_decode_first_audio_seconds`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ContainerKind {
    /// MP4, MOV, M4A.
    Mp4,
    /// Matroska and WebM.
    Matroska,
    /// Ogg.
    Ogg,
    /// MP3 (with or without ID3).
    Mp3,
    /// FLAC.
    Flac,
    /// RIFF WAVE.
    Wav,
    /// ADTS AAC.
    Aac,
    /// Anything else the demuxer accepted.
    Other,
}

impl ContainerKind {
    /// The label value.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Mp4 => "mp4",
            Self::Matroska => "matroska",
            Self::Ogg => "ogg",
            Self::Mp3 => "mp3",
            Self::Flac => "flac",
            Self::Wav => "wav",
            Self::Aac => "aac",
            Self::Other => "other",
        }
    }

    pub(crate) const fn code(self) -> u8 {
        self as u8
    }

    pub(crate) const fn from_code(code: u8) -> Option<Self> {
        Some(match code {
            0 => Self::Mp4,
            1 => Self::Matroska,
            2 => Self::Ogg,
            3 => Self::Mp3,
            4 => Self::Flac,
            5 => Self::Wav,
            6 => Self::Aac,
            7 => Self::Other,
            _ => return None,
        })
    }
}

/// A decoder the child opened. A video codec here is a bug in the child, and a test asserts it
/// never happens.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CodecKind {
    /// AAC.
    Aac,
    /// MP3.
    Mp3,
    /// Opus.
    Opus,
    /// Vorbis.
    Vorbis,
    /// FLAC.
    Flac,
    /// Linear PCM.
    Pcm,
    /// Another audio codec.
    OtherAudio,
    /// A video, subtitle or data decoder.
    NotAudio,
}

impl CodecKind {
    pub(crate) const fn code(self) -> u8 {
        self as u8
    }

    pub(crate) const fn from_code(code: u8) -> Option<Self> {
        Some(match code {
            0 => Self::Aac,
            1 => Self::Mp3,
            2 => Self::Opus,
            3 => Self::Vorbis,
            4 => Self::Flac,
            5 => Self::Pcm,
            6 => Self::OtherAudio,
            7 => Self::NotAudio,
            _ => return None,
        })
    }
}

/// What the child found before it decoded anything.
#[derive(Debug, Clone, PartialEq)]
pub struct StreamProbe {
    /// Container family.
    pub container: ContainerKind,
    /// Number of audio streams in the file.
    pub audio_streams: u32,
    /// The audio stream the child will decode.
    pub selected: u32,
    /// Duration the container declares, if it does.
    pub duration: Option<AudioSeconds>,
    /// Every decoder the child opened, in order.
    pub opened_decoders: Vec<CodecKind>,
}

/// Limits the child runs under.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DecodeLimits {
    /// `RLIMIT_CPU` in seconds.
    pub cpu_seconds: u32,
    /// `RLIMIT_AS` in MiB.
    pub address_space_mib: u32,
    /// Wall clock for the whole decode.
    pub wall_clock: Duration,
    /// Samples after which the decode is refused.
    pub max_samples: u64,
}

impl DecodeLimits {
    /// `RLIMIT_CPU = max(30 s, duration / min_rt_factor)` (`decode.min_rt_factor`); an unknown
    /// duration gets `fallback_duration`.
    pub fn cpu_seconds_for(
        declared: Option<AudioSeconds>,
        fallback_duration: AudioSeconds,
        min_rt_factor: f64,
    ) -> u32 {
        let seconds = declared.unwrap_or(fallback_duration).0.max(0.0) / min_rt_factor.max(1.0);
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "clamped to 30..=u32::MAX before the cast"
        )]
        {
            seconds.ceil().clamp(30.0, f64::from(u32::MAX)) as u32
        }
    }
}

/// One decode request.
#[derive(Debug, Clone)]
pub struct DecodeRequest {
    /// Which audio stream (`-map 0:a:N` numbering).
    pub audio_stream_index: u32,
    /// Duration the caller declared, if it did.
    pub declared_duration: Option<AudioSeconds>,
    /// Limits for the child.
    pub limits: DecodeLimits,
    /// The spool format the job plan chose; the child always emits s16.
    pub spool_format: PcmFormat,
}

/// One block of decoded audio.
#[derive(Debug)]
pub struct PcmBlock {
    /// Position in the stream, from 0, without gaps.
    pub index: u64,
    /// At most [`MAX_BLOCK_SAMPLES`] samples.
    pub samples: Box<[i16]>,
}

/// A running decode: the probe, then the blocks.
pub struct DecodeSession {
    /// Resolves once, when the child has opened the stream.
    pub probe: oneshot::Receiver<Result<StreamProbe, DecodeError>>,
    /// The blocks in order; ends with `None` only after a complete decode (the child's `Done`
    /// matched the samples delivered), otherwise with one `Err`, also when the decode failed
    /// before its probe (the probe then carries the same error).
    pub blocks: mpsc::Receiver<Result<PcmBlock, DecodeError>>,
}

/// Starts decodes.
pub trait Decoder: Send + Sync {
    /// Begins decoding `source`. Must be called inside a tokio runtime. Dropping the session
    /// cancels the decode.
    ///
    /// # Errors
    /// [`DecodeError`] when the decode cannot be started at all.
    fn start(
        &self,
        req: DecodeRequest,
        source: Arc<dyn MediaSource>,
    ) -> Result<DecodeSession, DecodeError>;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_cpu_limit_scales_with_duration_and_never_drops_below_thirty_seconds() {
        let secs = |d: f64, f: f64| {
            DecodeLimits::cpu_seconds_for(Some(AudioSeconds(d)), AudioSeconds(3600.0), f)
        };
        assert_eq!(secs(60.0, 20.0), 30);
        assert_eq!(secs(4.7 * 3600.0, 20.0), 846);
        assert_eq!(
            DecodeLimits::cpu_seconds_for(None, AudioSeconds(3600.0), 20.0),
            180
        );
        assert_eq!(secs(f64::MAX, 20.0), u32::MAX);
    }

    #[test]
    fn wire_codes_round_trip() {
        for code in 0..8 {
            assert_eq!(
                ContainerKind::from_code(code).map(ContainerKind::code),
                Some(code)
            );
            assert_eq!(CodecKind::from_code(code).map(CodecKind::code), Some(code));
        }
        assert!(ContainerKind::from_code(8).is_none() && CodecKind::from_code(8).is_none());
    }
}
