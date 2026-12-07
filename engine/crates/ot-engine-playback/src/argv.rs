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
//! NVENC (`h264_nvenc`, plan section 5): the same filter chain and the same forced keyframes at
//! `n·seg`, with `-forced-idr 1` so a forced keyframe is an IDR frame (ffmpeg-codecs: "If forcing
//! keyframes, force them as IDR frames"); `-rc vbr -cq 26 -b:v 0` is NVIDIA's constant-quality mode
//! ("Using FFmpeg with NVIDIA GPU Hardware Acceleration"). Decode and scale stay on the CPU.
//!
//! The copy route (`hls_copy`) keeps the source's video packets (`-c:v copy`) and encodes only the
//! audio. Its segments end at the source's own keyframes, so the plan comes from a scan
//! ([`scan_args`], [`crate::keyframes`]) and the seek is the container's, whose quirks differ
//! (a Matroska seek lands one keyframe early, a transport stream's `-ss` is relative to its start
//! time). Three options make every demuxer give one absolute timeline: `-copyts` (nothing is
//! rebased by ffmpeg), `-seek_timestamp 1` (`-ss` is that timeline's time, not an offset from the
//! container's start time) and `-avoid_negative_ts disabled`. A restart seeks a little before its
//! keyframe and the splitter drops the fragments before it ([`crate::splitter`]), whichever
//! keyframe the demuxer landed on. The splitter also shifts every fragment onto the plan's
//! timeline, so there is no `-output_ts_offset` here.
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
    /// The wire name (`hls_video`, `hls_audio`).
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
    /// The wire and cache-key name.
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
    /// Video and audio, or audio only.
    pub route: Route,
    /// Audio track (`-map 0:a:N?`).
    pub audio_stream: u32,
    /// Largest output height, lines (never upscaled).
    pub max_height: u32,
    /// The video encoder; [`Encoder::Cpu`] for every other route.
    pub encoder: Encoder,
}

/// Where every run's timeline starts: `tfdt` of playlist position `x` is `x + 1 s`.
pub const TIMELINE_ORIGIN_S: u64 = 1;

/// Bumped whenever the options below change, so a cache key never names bytes of another argv.
pub const PIPELINE_VERSION: u32 = 1;

/// How far before a keyframe a copy restart seeks, seconds: demuxers seek to the last keyframe at
/// or before the target, and a keyframe's own time is only known to a tick of its timescale.
const COPY_SEEK_MARGIN_S: f64 = 0.01;

/// The `movflags` of every job: one fragment per keyframe (`frag_keyframe`), no `mfra` trailer
/// whose offsets mean nothing once the stream is cut, and `frag_discont` so each track's first
/// `tfdt` comes from its packets.
const VIDEO_MOVFLAGS: &str =
    "+frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont";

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

/// The options that scan a file's keyframes (see [`crate::keyframes`]): the video packets only,
/// copied, on the absolute timeline the copy jobs write.
#[must_use]
pub fn scan_args() -> JobArgs {
    let mut input_options = Vec::new();
    push(&mut input_options, &["-threads", "1", "-copyts"]);
    let mut output_options = Vec::new();
    push(
        &mut output_options,
        &[
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-an",
            "-sn",
            "-dn",
            "-avoid_negative_ts",
            "disabled",
            "-f",
            "mp4",
            "-movflags",
            VIDEO_MOVFLAGS,
        ],
    );
    JobArgs {
        input_options,
        output_options,
    }
}

/// The AAC stereo 48 kHz audio encoder every route uses.
fn push_audio_encoder(out: &mut Vec<OsString>, threads: &str) {
    push(out, &["-threads", threads]);
    push(
        out,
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
}

fn push_clean_streams(out: &mut Vec<OsString>) {
    push(
        out,
        &["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"],
    );
}

/// The options of a job of `rendition` starting at segment `start_segment` of `plan`, with
/// `threads` encoder threads.
#[must_use]
pub fn job_args(
    rendition: &Rendition,
    plan: &SegmentPlan,
    start_segment: u32,
    threads: u32,
) -> JobArgs {
    if rendition.route == Route::Copy {
        return copy_args(rendition, plan, start_segment, threads);
    }
    let segment_seconds = plan.segment_seconds();
    let start = u64::from(start_segment) * u64::from(segment_seconds);
    let threads = threads.max(1).to_string();
    let mut input_options = Vec::new();
    push(&mut input_options, &["-threads", &threads]);
    if start > 0 {
        push(&mut input_options, &["-ss", &start.to_string()]);
    }
    let audio_map = format!("0:a:{}?", rendition.audio_stream);
    let mut out = Vec::new();
    if rendition.route == Route::Video {
        let scale = format!(
            "scale=-2:'min({},ih)':flags=bicubic",
            rendition.max_height.max(2)
        );
        let keyframes = format!("expr:gte(t,n_forced*{segment_seconds})");
        push(&mut out, &["-map", "0:v:0", "-map", &audio_map]);
        push_clean_streams(&mut out);
        match rendition.encoder {
            Encoder::Cpu => push(
                &mut out,
                &["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"],
            ),
            Encoder::Nvenc => push(
                &mut out,
                &[
                    "-c:v",
                    "h264_nvenc",
                    "-preset",
                    "p4",
                    "-tune",
                    "hq",
                    "-rc",
                    "vbr",
                    "-cq",
                    "26",
                    "-b:v",
                    "0",
                    "-forced-idr",
                    "1",
                ],
            ),
        }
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
        push(&mut out, &["-force_key_frames", &keyframes]);
        if rendition.encoder == Encoder::Cpu {
            // libx264 only: no extra keyframe at a scene cut (NVENC has none without lookahead).
            push(&mut out, &["-sc_threshold", "0"]);
        }
    } else {
        push(&mut out, &["-vn", "-map", &audio_map]);
        push_clean_streams(&mut out);
    }
    push_audio_encoder(&mut out, &threads);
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
    if rendition.route == Route::Video {
        // One fragment per GOP: every fragment starts on a forced keyframe.
        push(&mut out, &["-f", "mp4", "-movflags", VIDEO_MOVFLAGS]);
    } else {
        // Every audio frame is a sync sample, so fragments are cut by time instead. They are
        // short (80 ms asks for 4 AAC frames, 85 ms) because a segment boundary falls on the
        // first fragment that starts after it: the run from 0 and a run restarted at segment n
        // cut on different grids, and the hole where they meet is at most one fragment, under
        // hls.js's default `maxBufferHole` of 0.1 s. 1 s fragments (the plan's first draft)
        // would leave holes of up to 1 s at a seek splice.
        push(&mut out, &["-frag_duration", "80000"]);
        push(
            &mut out,
            &[
                "-f",
                "mp4",
                "-movflags",
                "+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont",
            ],
        );
    }
    JobArgs {
        input_options,
        output_options: out,
    }
}

/// The options of a copy job (`hls_copy`).
fn copy_args(
    rendition: &Rendition,
    plan: &SegmentPlan,
    start_segment: u32,
    threads: u32,
) -> JobArgs {
    let threads = threads.max(1).to_string();
    let mut input_options = Vec::new();
    push(&mut input_options, &["-threads", &threads, "-copyts"]);
    if let Some(seek) = plan.copy_seek_s(start_segment) {
        let seek = format!("{:.3}", (seek - COPY_SEEK_MARGIN_S).max(0.0));
        push(&mut input_options, &["-seek_timestamp", "1", "-ss", &seek]);
    }
    let audio_map = format!("0:a:{}?", rendition.audio_stream);
    let mut out = Vec::new();
    push(&mut out, &["-map", "0:v:0", "-map", &audio_map]);
    push_clean_streams(&mut out);
    push(&mut out, &["-c:v", "copy"]);
    if let Some(tag) = plan.copy_video_tag() {
        push(&mut out, &["-tag:v", tag]);
    }
    push_audio_encoder(&mut out, &threads);
    push(&mut out, &["-avoid_negative_ts", "disabled"]);
    push(&mut out, &["-f", "mp4", "-movflags", VIDEO_MOVFLAGS]);
    JobArgs {
        input_options,
        output_options: out,
    }
}
