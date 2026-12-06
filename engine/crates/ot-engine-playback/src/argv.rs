//! The ffmpeg options of one playback job (plan section 3.4), pure and snapshot-tested.
//!
//! The job writes one fragmented-MP4 stream to stdout. Seeking restarts the job with input
//! `-ss T`, `T = n·seg`. ffmpeg's accurate input seek (the default when transcoding) makes the
//! first output frame the one at `T`, and the encoder sees timestamps from 0, so libx264's
//! `-force_key_frames expr:gte(t,n_forced*seg)` (Jellyfin's `GetHlsVideoKeyFrameArguments`, with
//! `-sc_threshold 0`) puts keyframes at `T + k·seg`, on segment boundaries.
//!
//! Every run then shares one timeline: `tfdt = ORIGIN + playlist position`, checked against the
//! pinned ffmpeg by `tests/invariant.rs`. The plan's `-output_ts_offset T` alone does **not** do
//! that (measured with ffmpeg 8.1.4): the mp4 muxer rebases every fragmented track to start at
//! 0, so a restarted run's `tfdt` is 0 again. Three options together do:
//! - `+frag_discont` (Jellyfin's `-hls_segment_options movflags=+frag_discont`), so the muxer
//!   writes each track's first `tfdt` from its packets instead of 0;
//! - `-avoid_negative_ts disabled`, so the muxer does not shift the run to start at 0;
//! - `-output_ts_offset ORIGIN + T` with [`TIMELINE_ORIGIN_S`] = 1 s: the AAC encoder's priming
//!   puts the first audio packet 1024 samples before the first frame, which would be a negative
//!   (wrapped) `tfdt` in a run from 0. Players place fragments relative to the first one they
//!   load (hls.js `initPTS`), so the constant origin is invisible to them.
//!
//! Jellyfin's `-copyts` variant also gives absolute timestamps, but then the encoder sees `t`
//! from `T`, and `expr:gte(t,n_forced*seg)` forces a keyframe on every frame until `n_forced`
//! catches up.
//!
//! The runner of the media child adds the global options (`-hide_banner -nostdin ...`), the
//! input path and `pipe:1`; this module supplies the input and output options only, as the
//! runner's typed recipes do. Every value is a number or an enum: nothing comes from a caller as
//! a string.
//!
//! Docs: <https://ffmpeg.org/ffmpeg.html> (`-ss`, `-output_ts_offset`, `-force_key_frames`,
//! `-fps_mode`), <https://ffmpeg.org/ffmpeg-formats.html#mov_002c-mp4_002c-ismv> (`movflags`,
//! `frag_duration`), <https://trac.ffmpeg.org/wiki/Encode/H.264>.

use std::ffi::OsString;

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

/// Where every run's timeline starts: `tfdt` of playlist position `x` is `x + 1 s`.
pub const TIMELINE_ORIGIN_S: u64 = 1;

/// Bumped whenever the options below change, so a cache key never names bytes of another argv.
pub const PIPELINE_VERSION: u32 = 1;

/// Input and output options of one job.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct JobArgs {
    /// Before `-i`.
    pub input_options: Vec<OsString>,
    /// After `-i <input>`, before `pipe:1`.
    pub output_options: Vec<OsString>,
}

fn push(v: &mut Vec<OsString>, items: &[&str]) {
    v.extend(items.iter().map(OsString::from));
}

/// The options of a job of `rendition` starting at segment `start_segment` of
/// `segment_seconds`, with `threads` encoder threads.
#[must_use]
pub fn job_args(
    rendition: &Rendition,
    start_segment: u32,
    segment_seconds: u32,
    threads: u32,
) -> JobArgs {
    let start = u64::from(start_segment) * u64::from(segment_seconds);
    let threads = threads.max(1).to_string();
    let mut input_options = Vec::new();
    push(&mut input_options, &["-threads", &threads]);
    if start > 0 {
        push(&mut input_options, &["-ss", &start.to_string()]);
    }
    let audio_map = format!("0:a:{}?", rendition.audio_stream);
    let mut out = Vec::new();
    match rendition.route {
        Route::HlsVideo => {
            let scale = format!(
                "scale=-2:'min({},ih)':flags=bicubic",
                rendition.max_height.max(2)
            );
            let keyframes = format!("expr:gte(t,n_forced*{segment_seconds})");
            push(&mut out, &["-map", "0:v:0", "-map", &audio_map]);
            push(
                &mut out,
                &["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"],
            );
            push(
                &mut out,
                &["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"],
            );
            push(
                &mut out,
                &[
                    "-profile:v",
                    "high",
                    "-level:v",
                    "4.1",
                    "-pix_fmt",
                    "yuv420p",
                ],
            );
            push(&mut out, &["-vf", &scale, "-fps_mode", "cfr"]);
            push(
                &mut out,
                &["-force_key_frames", &keyframes, "-sc_threshold", "0"],
            );
        }
        Route::HlsAudio => {
            push(&mut out, &["-vn", "-map", &audio_map]);
            push(
                &mut out,
                &["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"],
            );
        }
    }
    push(&mut out, &["-threads", &threads]);
    push(
        &mut out,
        &[
            "-c:a",
            "aac",
            "-aac_coder",
            "fast",
            "-b:a",
            "128k",
            "-ac",
            "2",
            "-ar",
            "48000",
        ],
    );
    let offset = (start + TIMELINE_ORIGIN_S).to_string();
    push(
        &mut out,
        &[
            "-avoid_negative_ts",
            "disabled",
            "-output_ts_offset",
            &offset,
        ],
    );
    let movflags = match rendition.route {
        // One fragment per GOP: every fragment starts on a forced keyframe. `skip_trailer`: no
        // `mfra` index at the end, whose file offsets mean nothing once the stream is cut.
        Route::HlsVideo => {
            "+frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont"
        }
        // Every audio frame is a sync sample, so fragments are cut by time instead. They are
        // short (80 ms asks for 4 AAC frames, 85 ms) because a segment boundary falls on the
        // first fragment that starts after it: the run from 0 and a run restarted at segment n
        // cut on different grids, and the hole where they meet is at most one fragment, under
        // hls.js's default `maxBufferHole` of 0.1 s. 1 s fragments (the plan's first draft)
        // would leave holes of up to 1 s at a seek splice.
        Route::HlsAudio => "+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont",
    };
    if rendition.route == Route::HlsAudio {
        push(&mut out, &["-frag_duration", "80000"]);
    }
    push(&mut out, &["-f", "mp4", "-movflags", movflags]);
    JobArgs {
        input_options,
        output_options: out,
    }
}
