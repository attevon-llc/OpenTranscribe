//! What a session renders: the route and the choices that, with the file, key its cache.

use ot_engine_audio::ffmpeg::args::{PlaybackPipeline, PlaybackSpec, PlaybackVideo};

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

/// What a viewer's session asks of the video encoder (`video_encoder` on the wire).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum EncoderPolicy {
    /// libx264 always.
    Cpu,
    /// As much of the card as the session can get when it starts ([`crate::pipeline`]).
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
    /// Where a [`Route::Video`] rendition is decoded, scaled and encoded; two pipelines do not
    /// write the same bytes, so it is part of the key. [`PlaybackPipeline::Cpu`] for every other
    /// route.
    pub pipeline: PlaybackPipeline,
}

impl Rendition {
    /// The job of this rendition that starts at `start_segment` of `plan`.
    #[must_use]
    pub fn job(&self, plan: &SegmentPlan, start_segment: u32, threads: u32) -> PlaybackSpec {
        let video = match self.route {
            Route::Audio => PlaybackVideo::None,
            Route::Video => PlaybackVideo::Encode {
                max_height: self.max_height,
                pipeline: self.pipeline,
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
