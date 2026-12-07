//! What a session renders: the route and the choices that, with the file, key its cache.

use ot_engine_audio::ffmpeg::args::PlaybackSpec;

/// What a session renders.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Route {
    /// H.264 High + AAC, at most `max_height` lines.
    HlsVideo,
    /// AAC only.
    HlsAudio,
}

impl Route {
    /// The wire name (`hls_video`, `hls_audio`).
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::HlsVideo => "hls_video",
            Self::HlsAudio => "hls_audio",
        }
    }

    /// Parses a wire name.
    #[must_use]
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "hls_video" => Some(Self::HlsVideo),
            "hls_audio" => Some(Self::HlsAudio),
            _ => None,
        }
    }
}

/// The choices that make one rendition; with the file they are its cache key.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Rendition {
    /// Video and audio, or audio only.
    pub route: Route,
    /// Audio track (`-map 0:a:N?`).
    pub audio_stream: u32,
    /// Largest output height, lines (never upscaled).
    pub max_height: u32,
}

impl Rendition {
    /// The job of this rendition that starts at `start_segment`; a source without video plays
    /// audio only whatever the route asked.
    #[must_use]
    pub fn job(
        &self,
        has_video: bool,
        start_segment: u32,
        segment_seconds: u32,
        threads: u32,
    ) -> PlaybackSpec {
        PlaybackSpec {
            video: has_video && self.route == Route::HlsVideo,
            audio_stream: self.audio_stream,
            max_height: self.max_height,
            segment_seconds,
            start_segment,
            threads,
        }
    }
}
