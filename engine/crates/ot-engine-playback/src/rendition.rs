//! What a session renders: the route and the choices that, with the file, key its cache.

use ot_engine_audio::ffmpeg::args::{PlaybackEncoder, PlaybackSpec, PlaybackVideo};

use crate::playlist::SegmentPlan;

/// What a session renders.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Route {
    /// H.264 High + AAC, at most `max_height` lines.
    Video,
    /// The source's video packets, AAC audio; cut at the source's keyframes.
    Copy,
    /// AAC only.
    Audio,
}

impl Route {
    /// The wire name (`hls_video`, `hls_copy`, `hls_audio`).
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Video => "hls_video",
            Self::Copy => "hls_copy",
            Self::Audio => "hls_audio",
        }
    }

    /// Parses a wire name.
    #[must_use]
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "hls_video" => Some(Self::Video),
            "hls_copy" => Some(Self::Copy),
            "hls_audio" => Some(Self::Audio),
            _ => None,
        }
    }
}

/// What encodes the video of a [`Route::Video`] rendition. Two encoders do not write the same
/// init segment, so the encoder is part of the cache key and of a session for its whole life.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Encoder {
    /// libx264 on the CPU.
    Cpu,
    /// NVENC (`h264_nvenc`) on the GPU; decode and scale stay on the CPU.
    Nvenc,
}

impl Encoder {
    /// The cache-key name.
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Cpu => "cpu",
            Self::Nvenc => "nvenc",
        }
    }
}

/// What a viewer's session asks of the video encoder (`video_encoder` on the wire).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum EncoderPolicy {
    /// libx264 always.
    Cpu,
    /// NVENC when the host has a free hardware encoder when the session starts, else libx264.
    Auto,
}

impl EncoderPolicy {
    /// Parses a wire name.
    #[must_use]
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "cpu" => Some(Self::Cpu),
            "auto" => Some(Self::Auto),
            _ => None,
        }
    }
}

/// The choices that make one rendition; with the file they are its cache key.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Rendition {
    /// Video and audio, a copied picture, or audio only.
    pub route: Route,
    /// Audio track (`-map 0:a:N?`).
    pub audio_stream: u32,
    /// Largest output height, lines (never upscaled).
    pub max_height: u32,
    /// The video encoder; [`Encoder::Cpu`] for every other route.
    pub encoder: Encoder,
}

impl Rendition {
    /// The job of this rendition that starts at `start_segment` of `plan`.
    #[must_use]
    pub fn job(&self, plan: &SegmentPlan, start_segment: u32, threads: u32) -> PlaybackSpec {
        let video = match self.route {
            Route::Audio => PlaybackVideo::None,
            Route::Video => PlaybackVideo::Encode {
                max_height: self.max_height,
                encoder: match self.encoder {
                    Encoder::Cpu => PlaybackEncoder::X264,
                    Encoder::Nvenc => PlaybackEncoder::Nvenc,
                },
            },
            Route::Copy => PlaybackVideo::Copy {
                seek_ms: plan.copy_seek_ms(start_segment),
                tag: plan.copy_video_tag(),
            },
        };
        PlaybackSpec {
            video,
            audio_stream: self.audio_stream,
            segment_seconds: plan.segment_seconds(),
            start_segment,
            threads,
        }
    }
}
