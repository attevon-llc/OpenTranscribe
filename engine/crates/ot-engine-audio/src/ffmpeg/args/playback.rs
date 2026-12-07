//! The playback job's command lines: one fragmented-MP4 stream per run, on the HLS segment
//! grid, and the keyframe scan of a copy rendition.

use std::ffi::OsString;

use super::{OutputKind, Recipe, strings};

/// Where every playback run's timeline starts: `tfdt` of playlist position `x` is `x + 1 s`
/// ([`Recipe::playback`]).
pub const PLAYBACK_TIMELINE_ORIGIN_S: u64 = 1;

/// Bumped whenever [`Recipe::playback`] changes, so a playback cache key never names the bytes of
/// another command line.
pub const PLAYBACK_RECIPE_VERSION: u32 = 1;

/// How far before a copy job's first keyframe it seeks: demuxers seek to the last keyframe at or
/// before the target, and a keyframe's own time is only known to a tick of its timescale.
const COPY_SEEK_MARGIN_MS: u64 = 10;

/// One fragment per keyframe (`frag_keyframe`); `skip_trailer`: no `mfra` index, whose offsets
/// mean nothing once the stream is cut; `frag_discont`: each track's first `tfdt` comes from its
/// packets, not 0.
const PLAYBACK_VIDEO_MOVFLAGS: &str =
    "+frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont";

/// No subtitles, data, metadata or chapters in a playback stream.
const CLEAN_STREAMS: [&str; 6] = ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1"];

/// Where a playback job decodes, scales and encodes its video (docs/design/v080_media_playback_plan.md
/// section 5; the per-session choice is `ot-engine-playback`'s `pipeline`). Two encoders do not
/// write the same init segment, and NVDEC and the CUDA scaler do not write the same pixels as the
/// CPU, so the pipeline is part of a rendition's cache key ([`PlaybackPipeline::as_str`]).
///
/// The NVDEC variants read `-hwaccel cuda`: decoded frames are copied back to system memory by
/// ffmpeg itself (the `hwdownload` step, without the filter) unless `-hwaccel_output_format cuda`
/// keeps them on the card for `scale_cuda` and NVENC. "This option has no effect if the selected
/// hwaccel is not available or not supported by the chosen decoder" (ffmpeg.html, `-hwaccel`): a
/// source NVDEC cannot decode falls back to the CPU decoder in the download variants.
///
/// Docs: <https://ffmpeg.org/ffmpeg.html> (`-hwaccel`, `-hwaccel_output_format`),
/// <https://ffmpeg.org/ffmpeg-codecs.html#NVENC-encoders> ("For CUDA decoding followed by
/// encoding, use the input options -hwaccel cuda -hwaccel_output_format cuda"),
/// <https://ffmpeg.org/ffmpeg-filters.html#scale_005fcuda> (`w`/`h` take the `scale`
/// expressions; `format` converts `yuv420p10` to `nv12`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum PlaybackPipeline {
    /// CPU decode and scale, libx264.
    Cpu,
    /// CPU decode and scale, `h264_nvenc` (the source's codec has no NVDEC in this build).
    CpuNvenc,
    /// NVDEC decode, frames downloaded, CPU scale, libx264 (no NVENC session to be had).
    NvdecX264,
    /// NVDEC decode, frames downloaded, CPU scale, `h264_nvenc` (the build has no `scale_cuda`).
    NvdecNvenc,
    /// NVDEC decode, `scale_cuda`, `h264_nvenc`: frames never leave the card.
    Gpu,
}

impl PlaybackPipeline {
    /// The cache-key name (`cpu` and `nvenc` are the names of the CPU-decode pipelines before
    /// NVDEC existed, kept so their cached renditions stay valid).
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Cpu => "cpu",
            Self::CpuNvenc => "nvenc",
            Self::NvdecX264 => "nvdec-x264",
            Self::NvdecNvenc => "nvdec-nvenc",
            Self::Gpu => "gpu",
        }
    }

    /// Whether NVDEC decodes.
    #[must_use]
    pub fn decodes_on_gpu(self) -> bool {
        matches!(self, Self::NvdecX264 | Self::NvdecNvenc | Self::Gpu)
    }

    /// Whether NVENC encodes.
    #[must_use]
    pub fn encodes_on_gpu(self) -> bool {
        matches!(self, Self::CpuNvenc | Self::NvdecNvenc | Self::Gpu)
    }

    /// Whether the child opens the card at all.
    #[must_use]
    pub fn uses_gpu(self) -> bool {
        self != Self::Cpu
    }
}

/// What a playback job does with the source's video.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PlaybackVideo {
    /// No video: AAC only.
    None,
    /// Decode, scale to at most `max_height` lines (never up) and encode H.264 High.
    Encode {
        /// Largest output height, lines.
        max_height: u32,
        /// Where it is decoded, scaled and encoded.
        pipeline: PlaybackPipeline,
    },
    /// Keep the source's packets (`-c:v copy`); the job is cut at the source's keyframes.
    Copy {
        /// Where a restarted job seeks to, milliseconds on the source's own timeline (the
        /// keyframe it starts at); `None` reads from the start.
        seek_ms: Option<u64>,
        /// The sample-entry tag the MP4 muxer needs (`hvc1` for HEVC).
        tag: Option<&'static str>,
    },
}

/// One on-demand HLS playback job (docs/design/v080_media_playback_plan.md section 3.4).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PlaybackSpec {
    /// What happens to the video.
    pub video: PlaybackVideo,
    /// Audio track (`-map 0:a:N?`).
    pub audio_stream: u32,
    /// Length of one HLS segment, seconds (an encoded rendition's keyframe grid).
    pub segment_seconds: u32,
    /// The segment the job starts at (input seek `start_segment x segment_seconds` for an
    /// encoded rendition).
    pub start_segment: u32,
    /// Decoder and encoder threads.
    pub threads: u32,
}

/// The video encode of a playback job: scale to `max_height`, forced keyframes on the segment
/// grid (Jellyfin's `GetHlsVideoKeyFrameArguments`), H.264 High level 4.1.
fn encode_video(out: &mut Vec<OsString>, max_height: u32, pipeline: PlaybackPipeline, seg: u32) {
    let height = max_height.max(2);
    let keyframes = format!("expr:gte(t,n_forced*{seg})");
    if pipeline.encodes_on_gpu() {
        // NVIDIA's constant-quality mode (-rc vbr -cq N -b:v 0); -forced-idr makes a forced
        // keyframe an IDR frame (ffmpeg-codecs, NVENC options).
        out.extend(strings(&[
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
        ]));
    } else {
        out.extend(strings(&[
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        ]));
    }
    out.extend(strings(&["-profile:v", "high", "-level:v", "4.1"]));
    if pipeline == PlaybackPipeline::Gpu {
        // Frames stay CUDA frames: `scale_cuda` converts to 8-bit 4:2:0 itself, and a
        // `-pix_fmt` would ask for a software conversion of hardware frames.
        let scale = format!("scale_cuda=w=-2:h='min({height},ih)':interp_algo=bicubic:format=nv12");
        out.extend(strings(&["-vf", &scale]));
    } else {
        let scale = format!("scale=-2:'min({height},ih)':flags=bicubic");
        out.extend(strings(&["-pix_fmt", "yuv420p", "-vf", &scale]));
    }
    out.extend(strings(&["-fps_mode", "cfr"]));
    out.extend(strings(&["-force_key_frames", &keyframes]));
    if !pipeline.encodes_on_gpu() {
        // libx264 only: no extra keyframe at a scene cut (NVENC has none without lookahead).
        out.extend(strings(&["-sc_threshold", "0"]));
    }
}

impl Recipe {
    /// One playback job: a single fragmented-MP4 stream on stdout, which the playback service
    /// cuts into HLS segments by fragment start time.
    ///
    /// A seek restarts the job with input `-ss T`, `T = start_segment x seg`. ffmpeg's accurate
    /// input seek makes the first output frame the one at `T`, and the encoder sees timestamps
    /// from 0, so libx264's `-force_key_frames expr:gte(t,n_forced*seg)` with `-sc_threshold 0`
    /// (Jellyfin's `GetHlsVideoKeyFrameArguments`) puts keyframes at `T + k x seg`.
    ///
    /// Every run then shares one timeline, `tfdt = ORIGIN + playlist position` (measured with the
    /// pinned ffmpeg 8.1.4 by ot-engine-playback's `tests/invariant.rs`). `-output_ts_offset T`
    /// alone does not do it: the mp4 muxer rebases every fragmented track to 0. Together:
    /// - `+frag_discont` (Jellyfin's `-hls_segment_options movflags=+frag_discont`), so the muxer
    ///   writes each track's first `tfdt` from its packets;
    /// - `-avoid_negative_ts disabled`, so the run is not shifted to start at 0;
    /// - `-output_ts_offset ORIGIN + T` with [`PLAYBACK_TIMELINE_ORIGIN_S`]: AAC priming puts the
    ///   first audio packet 1024 samples before the first frame, a negative `tfdt` in a run from
    ///   0 otherwise. Players place fragments relative to the first one they load (hls.js
    ///   `initPTS`), so the origin is invisible to them.
    ///
    /// Jellyfin's `-copyts` variant was not taken: the encoder then sees `t` from `T` and
    /// `force_key_frames` keys every frame until `n_forced` catches up.
    ///
    /// Video fragments are one GOP (`frag_keyframe`). Audio-only fragments are cut by time at
    /// 80 ms (4 AAC frames): a segment boundary falls on the first fragment after it, so where a
    /// run from 0 meets a restarted run the hole is at most one fragment, under hls.js's default
    /// `maxBufferHole` of 0.1 s. `skip_trailer`: no `mfra` index, whose offsets mean nothing once
    /// the stream is cut.
    ///
    /// Docs: <https://ffmpeg.org/ffmpeg.html> (`-ss`, `-output_ts_offset`, `-avoid_negative_ts`,
    /// `-force_key_frames`, `-fps_mode`), <https://ffmpeg.org/ffmpeg-formats.html#mov_002c-mp4_002c-ismv>.
    pub fn playback(spec: &PlaybackSpec) -> Self {
        let start = u64::from(spec.start_segment) * u64::from(spec.segment_seconds);
        let threads = spec.threads.max(1).to_string();
        let mut input_options = strings(&["-threads", &threads]);
        let audio_map = format!("0:a:{}?", spec.audio_stream);
        let mut out = Vec::new();
        match spec.video {
            PlaybackVideo::None => {
                if start > 0 {
                    input_options.extend(strings(&["-ss", &start.to_string()]));
                }
                out.extend(strings(&["-vn", "-map", &audio_map]));
                out.extend(CLEAN_STREAMS.map(OsString::from));
            }
            PlaybackVideo::Encode {
                max_height,
                pipeline,
            } => {
                if pipeline.decodes_on_gpu() {
                    input_options.extend(strings(&["-hwaccel", "cuda"]));
                }
                if pipeline == PlaybackPipeline::Gpu {
                    input_options.extend(strings(&["-hwaccel_output_format", "cuda"]));
                }
                if start > 0 {
                    input_options.extend(strings(&["-ss", &start.to_string()]));
                }
                out.extend(strings(&["-map", "0:v:0", "-map", &audio_map]));
                out.extend(CLEAN_STREAMS.map(OsString::from));
                encode_video(&mut out, max_height, pipeline, spec.segment_seconds);
            }
            PlaybackVideo::Copy { seek_ms, tag } => {
                input_options.extend(strings(&["-copyts"]));
                if let Some(ms) = seek_ms {
                    let seek = format!(
                        "{:.3}",
                        ms.saturating_sub(COPY_SEEK_MARGIN_MS) as f64 / 1000.0
                    );
                    input_options.extend(strings(&["-seek_timestamp", "1", "-ss", &seek]));
                }
                out.extend(strings(&["-map", "0:v:0", "-map", &audio_map]));
                out.extend(CLEAN_STREAMS.map(OsString::from));
                out.extend(strings(&["-c:v", "copy"]));
                if let Some(tag) = tag {
                    out.extend(strings(&["-tag:v", tag]));
                }
            }
        }
        out.extend(strings(&["-threads", &threads]));
        out.extend(strings(&[
            "-c:a",
            "aac",
            "-aac_coder",
            "fast",
            "-b:a",
            "128k",
        ]));
        out.extend(strings(&["-ac", "2", "-ar", "48000"]));
        match spec.video {
            // Encoded runs write the timeline themselves: the origin plus the playlist position.
            PlaybackVideo::None | PlaybackVideo::Encode { .. } => {
                let offset = (start + PLAYBACK_TIMELINE_ORIGIN_S).to_string();
                out.extend(strings(&[
                    "-avoid_negative_ts",
                    "disabled",
                    "-output_ts_offset",
                    &offset,
                ]));
            }
            // A copy keeps the source's times; the splitter moves them onto the plan's timeline.
            PlaybackVideo::Copy { .. } => {
                out.extend(strings(&["-avoid_negative_ts", "disabled"]));
            }
        }
        let movflags = if spec.video == PlaybackVideo::None {
            out.extend(strings(&["-frag_duration", "80000"]));
            "+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont"
        } else {
            PLAYBACK_VIDEO_MOVFLAGS
        };
        out.extend(strings(&["-f", "mp4", "-movflags", movflags]));
        let gpu =
            matches!(spec.video, PlaybackVideo::Encode { pipeline, .. } if pipeline.uses_gpu());
        let mut recipe = Self::ffmpeg(input_options, out, OutputKind::Stdout);
        recipe.gpu = gpu;
        recipe
    }

    /// The keyframe scan of a copy rendition: the video packets only, copied, as fragmented MP4
    /// with one fragment per keyframe, on the absolute timeline a copy job writes, so each
    /// fragment's `tfdt` is a keyframe time. Demux and mux only, no decode.
    pub fn keyframe_scan() -> Self {
        let mut out = strings(&["-map", "0:v:0", "-c:v", "copy", "-an", "-sn", "-dn"]);
        out.extend(strings(&["-avoid_negative_ts", "disabled", "-f", "mp4"]));
        out.extend(strings(&["-movflags", PLAYBACK_VIDEO_MOVFLAGS]));
        Self::ffmpeg(strings(&["-copyts"]), out, OutputKind::Stdout)
    }
}

#[cfg(test)]
mod tests {
    use std::path::Path;

    use super::*;

    fn line_of(recipe: &Recipe) -> String {
        recipe
            .command_line(Some(Path::new("/c/source")), None)
            .iter()
            .map(|s| s.to_string_lossy().into_owned())
            .collect::<Vec<_>>()
            .join(" ")
    }

    fn playback_line(video: bool, start_segment: u32) -> String {
        let spec = PlaybackSpec {
            video: if video {
                PlaybackVideo::Encode {
                    max_height: 720,
                    pipeline: PlaybackPipeline::Cpu,
                }
            } else {
                PlaybackVideo::None
            },
            audio_stream: u32::from(video),
            segment_seconds: 6,
            start_segment,
            threads: 2,
        };
        Recipe::playback(&spec)
            .command_line(Some(Path::new("/c/source")), None)
            .iter()
            .map(|s| s.to_string_lossy().into_owned())
            .collect::<Vec<_>>()
            .join(" ")
    }

    #[test]
    fn the_playback_video_line_is_the_plan_s_with_the_measured_seek_flags() {
        assert_eq!(
            playback_line(true, 5),
            "-hide_banner -nostdin -nostats -loglevel info -threads 1 -threads 2 -ss 30 \
-i /c/source -map 0:v:0 -map 0:a:1? -sn -dn -map_metadata -1 -map_chapters -1 \
-c:v libx264 -preset veryfast -crf 23 -profile:v high -level:v 4.1 -pix_fmt yuv420p \
-vf scale=-2:'min(720,ih)':flags=bicubic -fps_mode cfr \
-force_key_frames expr:gte(t,n_forced*6) -sc_threshold 0 -threads 2 \
-c:a aac -aac_coder fast -b:a 128k -ac 2 -ar 48000 \
-avoid_negative_ts disabled -output_ts_offset 31 \
-f mp4 -movflags +frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont pipe:1"
        );
    }

    #[test]
    fn the_playback_audio_line_has_short_fragments_and_no_seek_at_zero() {
        assert_eq!(
            playback_line(false, 0),
            "-hide_banner -nostdin -nostats -loglevel info -threads 1 -threads 2 \
-i /c/source -vn -map 0:a:0? -sn -dn -map_metadata -1 -map_chapters -1 -threads 2 \
-c:a aac -aac_coder fast -b:a 128k -ac 2 -ar 48000 \
-avoid_negative_ts disabled -output_ts_offset 1 -frag_duration 80000 \
-f mp4 -movflags +empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont pipe:1"
        );
    }

    fn encode_line(pipeline: PlaybackPipeline) -> (String, bool) {
        let spec = PlaybackSpec {
            video: PlaybackVideo::Encode {
                max_height: 720,
                pipeline,
            },
            audio_stream: 0,
            segment_seconds: 6,
            start_segment: 5,
            threads: 2,
        };
        let recipe = Recipe::playback(&spec);
        (line_of(&recipe), recipe.uses_gpu())
    }

    const NVENC: &str = "-c:v h264_nvenc -preset p4 -tune hq -rc vbr -cq 26 -b:v 0 -forced-idr 1 \
-profile:v high -level:v 4.1";
    const TAIL: &str = "-fps_mode cfr -force_key_frames expr:gte(t,n_forced*6) -threads 2 \
-c:a aac -aac_coder fast -b:a 128k -ac 2 -ar 48000 \
-avoid_negative_ts disabled -output_ts_offset 31 \
-f mp4 -movflags +frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont pipe:1";
    const MAP: &str =
        "-i /c/source -map 0:v:0 -map 0:a:0? -sn -dn -map_metadata -1 -map_chapters -1";
    const HEAD: &str = "-hide_banner -nostdin -nostats -loglevel info -threads 1 -threads 2";
    const CPU_SCALE: &str = "-pix_fmt yuv420p -vf scale=-2:'min(720,ih)':flags=bicubic";

    #[test]
    fn the_nvenc_line_forces_idr_keyframes_on_the_segment_grid_and_keeps_the_cpu_filters() {
        assert_eq!(
            encode_line(PlaybackPipeline::CpuNvenc),
            (
                format!("{HEAD} -ss 30 {MAP} {NVENC} {CPU_SCALE} {TAIL}"),
                true
            )
        );
    }

    #[test]
    fn the_gpu_line_keeps_frames_on_the_card_from_nvdec_through_scale_cuda_to_nvenc() {
        assert_eq!(
            encode_line(PlaybackPipeline::Gpu),
            (
                format!(
                    "{HEAD} -hwaccel cuda -hwaccel_output_format cuda -ss 30 {MAP} {NVENC} \
-vf scale_cuda=w=-2:h='min(720,ih)':interp_algo=bicubic:format=nv12 {TAIL}"
                ),
                true
            )
        );
    }

    #[test]
    fn the_nvdec_lines_download_frames_for_the_cpu_scaler() {
        assert_eq!(
            encode_line(PlaybackPipeline::NvdecNvenc),
            (
                format!("{HEAD} -hwaccel cuda -ss 30 {MAP} {NVENC} {CPU_SCALE} {TAIL}"),
                true
            )
        );
        assert_eq!(
            encode_line(PlaybackPipeline::NvdecX264),
            (
                format!(
                    "{HEAD} -hwaccel cuda -ss 30 {MAP} -c:v libx264 -preset veryfast -crf 23 \
-profile:v high -level:v 4.1 {CPU_SCALE} -fps_mode cfr -force_key_frames expr:gte(t,n_forced*6) \
-sc_threshold 0 -threads 2 -c:a aac -aac_coder fast -b:a 128k -ac 2 -ar 48000 \
-avoid_negative_ts disabled -output_ts_offset 31 \
-f mp4 -movflags +frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont pipe:1"
                ),
                true
            )
        );
        let (cpu, gpu) = encode_line(PlaybackPipeline::Cpu);
        assert!(!gpu && !cpu.contains("hwaccel") && !cpu.contains("nvenc"));
    }

    #[test]
    fn the_copy_line_keeps_the_video_seeks_by_timestamp_and_tags_hevc() {
        let copy = |seek_ms, tag| PlaybackSpec {
            video: PlaybackVideo::Copy { seek_ms, tag },
            audio_stream: 1,
            segment_seconds: 6,
            start_segment: 1,
            threads: 2,
        };
        assert_eq!(
            line_of(&Recipe::playback(&copy(Some(13_700), Some("hvc1")))),
            "-hide_banner -nostdin -nostats -loglevel info -threads 1 -threads 2 -copyts \
-seek_timestamp 1 -ss 13.690 \
-i /c/source -map 0:v:0 -map 0:a:1? -sn -dn -map_metadata -1 -map_chapters -1 \
-c:v copy -tag:v hvc1 -threads 2 -c:a aac -aac_coder fast -b:a 128k -ac 2 -ar 48000 \
-avoid_negative_ts disabled \
-f mp4 -movflags +frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont pipe:1"
        );
        let from_start = line_of(&Recipe::playback(&copy(None, None)));
        assert!(from_start.contains("-copyts -i /c/source") && !from_start.contains("-ss"));
        assert!(!from_start.contains("-tag:v"));
    }

    #[test]
    fn the_keyframe_scan_copies_video_packets_on_the_absolute_timeline() {
        assert_eq!(
            line_of(&Recipe::keyframe_scan()),
            "-hide_banner -nostdin -nostats -loglevel info -threads 1 -copyts -i /c/source \
-map 0:v:0 -c:v copy -an -sn -dn -avoid_negative_ts disabled -f mp4 \
-movflags +frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont pipe:1"
        );
    }
}
