//! Typed ffmpeg command lines. Nothing here takes a string from a caller: every value is a number,
//! an enum or a path the runner chose.

use std::ffi::OsString;
use std::path::Path;

mod playback;

pub use playback::{
    PLAYBACK_RECIPE_VERSION, PLAYBACK_TIMELINE_ORIGIN_S, PlaybackPipeline, PlaybackSpec,
    PlaybackVideo,
};

/// Which binary of the pinned build a recipe runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Tool {
    /// `ffmpeg`.
    Ffmpeg,
    /// `ffprobe`, next to it in the same `bin` directory.
    Ffprobe,
}

/// Where the child's output goes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum OutputKind {
    /// Streamed to stdout (`pipe:1`), read by the parent.
    Stdout,
    /// One file the runner creates in its output directory, at most `max_bytes`.
    File {
        /// `RLIMIT_FSIZE` of the child.
        max_bytes: u64,
    },
}

/// The thumbnail choices (v0.7.0's `THUMBNAIL_*` constants, sent by the caller).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ThumbnailSpec {
    /// Input seek, seconds.
    pub seek_s: f64,
    /// Candidate frames sampled per second.
    pub sample_fps: u32,
    /// Frames handed to the `thumbnail` filter.
    pub candidates: u32,
    /// A frame at least this % black is not a candidate.
    pub black_percent: u32,
    /// Longest edge, pixels (never upscaled).
    pub max_dimension: u32,
    /// WebP quality, 0-100.
    pub quality: u32,
}

/// The rendition choices.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RenditionSpec {
    /// Audio track (`-map 0:a:N?`).
    pub audio_stream: u32,
    /// AAC bitrate, kb/s.
    pub bitrate_kbps: u32,
    /// `-ac 2` (the source has more than two channels).
    pub downmix_to_stereo: bool,
    /// `-ar 48000` (the source is above 48 kHz).
    pub resample_to_48k: bool,
    /// Largest output, bytes (`RLIMIT_FSIZE` of the child).
    pub max_bytes: u64,
}

/// How a recording is stitched (`Media.Stitch`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StitchSpec {
    /// Container of the result, as a file extension without the dot (`mp4`, `mkv`): ffmpeg picks
    /// the muxer from it.
    extension: String,
    /// Stream-copy (the parts share their codecs) instead of re-encoding to H.264/AAC.
    pub copy: bool,
    /// Largest output, bytes (`RLIMIT_FSIZE` of the child).
    pub max_bytes: u64,
}

impl StitchSpec {
    /// A stitch into `extension`; `None` when it is not 1 to 8 lowercase letters or digits.
    pub fn new(extension: &str, copy: bool, max_bytes: u64) -> Option<Self> {
        let valid = (1..=8).contains(&extension.len())
            && extension
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit());
        valid.then(|| Self {
            extension: extension.to_owned(),
            copy,
            max_bytes,
        })
    }
}

/// How an audio export is encoded.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum ExportCodec {
    /// MP3 by libmp3lame, VBR quality 2.
    Mp3,
    /// 16-bit PCM in a WAV file.
    Wav,
    /// Lossless FLAC by the native encoder.
    Flac,
    /// The source's codec copied into the container the extension names (`m4a`, `flac`, ...).
    Copy(&'static str),
}

impl ExportCodec {
    /// The extension of the file, without its dot.
    pub(crate) fn extension(self) -> &'static str {
        match self {
            Self::Mp3 => "mp3",
            Self::Wav => "wav",
            Self::Flac => "flac",
            Self::Copy(extension) => extension,
        }
    }
}

/// The audio export choices.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct AudioExportSpec {
    /// Audio track (`-map 0:a:N?`).
    pub audio_stream: u32,
    /// How the track is written.
    pub codec: ExportCodec,
    /// Largest output, bytes (`RLIMIT_FSIZE` of the child).
    pub max_bytes: u64,
}

/// The container of a subtitle mux.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SubtitleTarget {
    /// MP4 with a `mov_text` track.
    Mp4,
    /// Matroska with an SRT track.
    Mkv,
}

/// A subtitle mux: the video's streams copied, an SRT track added.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SubtitleMuxSpec {
    /// The container of the result.
    pub target: SubtitleTarget,
    /// Largest output, bytes (`RLIMIT_FSIZE` of the child).
    pub max_bytes: u64,
}

/// A stretch of one audio stream to decode (`MediaService.Align`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SpanSpec {
    /// Audio track (`-map 0:a:N`).
    pub audio_stream: u32,
    /// Where the stretch starts, seconds on the recording.
    pub start_s: f64,
    /// How long it is, seconds.
    pub duration_s: f64,
}

/// What to run, without the input and output locations (the runner supplies those).
#[derive(Debug, Clone)]
pub struct Recipe {
    pub(crate) tool: Tool,
    pub(crate) input_options: Vec<OsString>,
    pub(crate) output_options: Vec<OsString>,
    pub(crate) output: OutputKind,
    pub(crate) output_suffix: String,
    /// The child opens the card (NVDEC, NVENC or `scale_cuda`), so it runs in the GPU sandbox
    /// profile.
    pub(crate) gpu: bool,
}

fn strings(items: &[&str]) -> Vec<OsString> {
    items.iter().map(OsString::from).collect()
}

impl Recipe {
    /// Decodes audio stream `audio_stream` (`-map 0:a:N`, the numbering `audio_processor` used) to
    /// s16le 16 kHz mono on stdout. Video, subtitle and data streams are discarded at the demuxer
    /// (`-vn -sn -dn` as input options) and never mapped, so no decoder but the one audio
    /// decoder is opened.
    pub(crate) fn audio_decode(audio_stream: u32) -> Self {
        Self::pcm_decode(audio_stream, None)
    }

    /// The same decode of only `[start_s, start_s + duration_s)` of the stream: `-ss` before the
    /// input (ffmpeg's accurate seek, which decodes and discards up to the start, so a piped
    /// input is read to that point) and `-t` after it, which ends the output at the duration.
    /// The samples are those of the whole-file decode over that range, from the same decoder,
    /// downmix and resampler.
    pub(crate) fn audio_span(span: &SpanSpec) -> Self {
        Self::pcm_decode(span.audio_stream, Some((span.start_s, span.duration_s)))
    }

    fn pcm_decode(audio_stream: u32, span: Option<(f64, f64)>) -> Self {
        let mut input_options = strings(&["-vn", "-sn", "-dn"]);
        let mut output_options = strings(&["-map"]);
        output_options.push(format!("0:a:{audio_stream}").into());
        output_options.extend(strings(&[
            "-vn",
            "-sn",
            "-dn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
        ]));
        if let Some((start_s, duration_s)) = span {
            input_options.extend(strings(&["-ss"]));
            input_options.push(format!("{:.3}", start_s.max(0.0)).into());
            output_options.extend(strings(&["-t"]));
            output_options.push(format!("{:.3}", duration_s.max(0.0)).into());
        }
        output_options.extend(strings(&["-f", "s16le"]));
        Self::ffmpeg(input_options, output_options, OutputKind::Stdout)
    }

    /// The container header as JSON on stdout (`ffprobe -show_format -show_streams`): format,
    /// tags, and every stream with its dimensions, rates and tags.
    pub(crate) fn probe_json() -> Self {
        Self {
            tool: Tool::Ffprobe,
            input_options: Vec::new(),
            output_options: strings(&[
                "-v",
                "error",
                "-of",
                "json",
                "-show_format",
                "-show_streams",
            ]),
            output: OutputKind::Stdout,
            output_suffix: String::new(),
            gpu: false,
        }
    }

    /// Audio stream `audio_stream` as a 16 kHz mono s16 WAV file: the recording the
    /// diarization and cloud providers read. Same stream selection and discarded streams as
    /// [`Recipe::audio_decode`].
    pub(crate) fn wav_16k_mono(audio_stream: u32, max_bytes: u64) -> Self {
        let mut output_options = strings(&["-map"]);
        output_options.push(format!("0:a:{audio_stream}").into());
        output_options.extend(strings(&[
            "-vn",
            "-sn",
            "-dn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            "-f",
            "wav",
        ]));
        let mut recipe = Self::ffmpeg(
            strings(&["-vn", "-sn", "-dn"]),
            output_options,
            OutputKind::File { max_bytes },
        );
        recipe.output_suffix = ".wav".into();
        recipe
    }

    /// One audio track as an audio-only file (v0.7.0's `audio_extraction`): `-map 0:a:N?`, video,
    /// subtitles and data dropped, and the muxer chosen by the output's extension.
    pub(crate) fn audio_export(spec: &AudioExportSpec) -> Self {
        let mut output_options = strings(&["-map"]);
        output_options.push(format!("0:a:{}?", spec.audio_stream).into());
        output_options.extend(strings(&["-vn", "-sn", "-dn"]));
        output_options.extend(match spec.codec {
            ExportCodec::Mp3 => strings(&["-c:a", "libmp3lame", "-q:a", "2"]),
            ExportCodec::Wav => strings(&["-c:a", "pcm_s16le"]),
            ExportCodec::Flac => strings(&["-c:a", "flac"]),
            ExportCodec::Copy(_) => strings(&["-c:a", "copy"]),
        });
        let mut recipe = Self::ffmpeg(
            Vec::new(),
            output_options,
            OutputKind::File {
                max_bytes: spec.max_bytes,
            },
        );
        recipe.output_suffix = format!(".{}", spec.codec.extension());
        recipe
    }

    /// The video's video and audio streams copied and the SRT file at `subtitles` added as a
    /// default English track (v0.7.0's `embed_subtitles_in_video`). `subtitles` is a second input
    /// the runner wrote and lets the child read.
    pub(crate) fn subtitle_mux(spec: &SubtitleMuxSpec, subtitles: &Path) -> Self {
        let (codec, suffix) = match spec.target {
            SubtitleTarget::Mp4 => ("mov_text", ".mp4"),
            SubtitleTarget::Mkv => ("srt", ".mkv"),
        };
        let mut output_options = strings(&["-i"]);
        output_options.push(subtitles.as_os_str().to_owned());
        output_options.extend(strings(&[
            "-map",
            "0:v",
            "-map",
            "0:a",
            "-map",
            "1:0",
            "-c:v",
            "copy",
            "-c:a",
            "copy",
            "-c:s",
            codec,
            "-disposition:s:0",
            "default",
            "-metadata:s:s:0",
            "language=eng",
            "-metadata:s:s:0",
            "title=English (Auto-generated)",
        ]));
        let mut recipe = Self::ffmpeg(
            Vec::new(),
            output_options,
            OutputKind::File {
                max_bytes: spec.max_bytes,
            },
        );
        recipe.output_suffix = suffix.into();
        recipe
    }

    /// The parts listed in the input file, joined by the concat demuxer: every stream copied, or
    /// re-encoded to H.264 and AAC when the parts differ (v0.7.0's `stitch_files`).
    pub(crate) fn stitch(spec: &StitchSpec) -> Self {
        let output_options = if spec.copy {
            strings(&["-c", "copy"])
        } else {
            strings(&["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"])
        };
        let mut recipe = Self::ffmpeg(
            strings(&["-f", "concat", "-safe", "0"]),
            output_options,
            OutputKind::File {
                max_bytes: spec.max_bytes,
            },
        );
        recipe.output_suffix = format!(".{}", spec.extension);
        recipe
    }

    pub(crate) fn ffmpeg(
        input_options: Vec<OsString>,
        output_options: Vec<OsString>,
        output: OutputKind,
    ) -> Self {
        Self {
            tool: Tool::Ffmpeg,
            input_options,
            output_options,
            output,
            output_suffix: String::new(),
            gpu: false,
        }
    }

    /// One thumbnail as WebP on stdout: the filter chain of v0.7.0's `services/thumbnail.py`
    /// (sample at `fps`, optionally drop frames at least `black_percent` % black, take the most
    /// representative of `candidates` frames, scale the longest edge down to `max_dimension`,
    /// never up), from `seek_s` seconds in.
    pub(crate) fn thumbnail(spec: &ThumbnailSpec, skip_black: bool) -> Self {
        let mut chain = format!("fps={}", spec.sample_fps);
        if skip_black {
            chain.push_str(&format!(
                ",blackframe=amount=0:thresh=32,metadata=mode=select:key=lavfi.blackframe.pblack:value={}:function=less",
                spec.black_percent
            ));
        }
        chain.push_str(&format!(
            ",thumbnail=n={},scale=min({}\\,iw):-1",
            spec.candidates, spec.max_dimension
        ));
        let mut input_options = strings(&["-ss"]);
        input_options.push(format!("{:.3}", spec.seek_s.max(0.0)).into());
        input_options.extend(strings(&["-an", "-sn", "-dn"]));
        let mut output_options = strings(&["-vf"]);
        output_options.push(chain.into());
        // The single-image encoder: the webp muxer's default in ffmpeg 8 is libwebp_anim, which
        // fails to flush with "Cannot allocate memory" when every frame was filtered out (the
        // all-black first pass), where libwebp writes nothing and exits 0.
        output_options.extend(strings(&[
            "-frames:v",
            "1",
            "-c:v",
            "libwebp",
            "-f",
            "webp",
            "-q:v",
        ]));
        output_options.push(spec.quality.to_string().into());
        Self::ffmpeg(input_options, output_options, OutputKind::Stdout)
    }

    /// An AAC/M4A playback rendition of one audio track, as v0.7.0's
    /// `playback_rendition.build_encode_command` wrote it: `-aac_coder fast` at `bitrate_kbps`,
    /// stereo when the source has more channels, 48 kHz when it is above, `+faststart`.
    pub(crate) fn rendition(spec: &RenditionSpec) -> Self {
        let mut output_options = strings(&["-map"]);
        output_options.push(format!("0:a:{}?", spec.audio_stream).into());
        output_options.extend(strings(&[
            "-vn",
            "-sn",
            "-dn",
            "-c:a",
            "aac",
            "-aac_coder",
            "fast",
            "-b:a",
        ]));
        output_options.push(format!("{}k", spec.bitrate_kbps).into());
        if spec.downmix_to_stereo {
            output_options.extend(strings(&["-ac", "2"]));
        }
        if spec.resample_to_48k {
            output_options.extend(strings(&["-ar", "48000"]));
        }
        output_options.extend(strings(&["-movflags", "+faststart", "-f", "ipod"]));
        Self::ffmpeg(
            Vec::new(),
            output_options,
            OutputKind::File {
                max_bytes: spec.max_bytes,
            },
        )
    }

    /// The binary the recipe runs.
    pub(crate) fn tool(&self) -> Tool {
        self.tool
    }

    /// The suffix of the output file (`.wav`), empty when the muxer is chosen by `-f`.
    pub(crate) fn output_suffix(&self) -> &str {
        &self.output_suffix
    }

    /// The output kind.
    pub(crate) fn output(&self) -> OutputKind {
        self.output
    }

    /// Whether the child opens the card, and so runs in the GPU sandbox profile.
    pub(crate) fn uses_gpu(&self) -> bool {
        self.gpu
    }

    /// The full argument list for `input` (`None`: stdin) and `output` (`None`: stdout).
    pub(crate) fn command_line(
        &self,
        input: Option<&Path>,
        output: Option<&Path>,
    ) -> Vec<OsString> {
        let input_arg =
            input.map_or_else(|| OsString::from("pipe:0"), |p| p.as_os_str().to_owned());
        if self.tool == Tool::Ffprobe {
            // ffprobe takes neither `-nostdin`, `-nostats` nor `-threads`.
            let mut args = strings(&["-hide_banner"]);
            args.extend(self.input_options.iter().cloned());
            args.push("-i".into());
            args.push(input_arg);
            args.extend(self.output_options.iter().cloned());
            return args;
        }
        let mut args = strings(&[
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-loglevel",
            "info",
            "-threads",
            "1",
        ]);
        args.extend(self.input_options.iter().cloned());
        args.push("-i".into());
        args.push(input_arg);
        args.extend(self.output_options.iter().cloned());
        match (self.output, output) {
            (_, None) => args.push("pipe:1".into()),
            (_, Some(path)) => {
                args.push("-y".into());
                args.push(path.as_os_str().to_owned());
            }
        }
        args
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_decode_maps_one_audio_stream_and_discards_the_rest() {
        let line = Recipe::audio_decode(2).command_line(None, None);
        let line: Vec<String> = line
            .iter()
            .map(|s| s.to_string_lossy().into_owned())
            .collect();
        let input = line.iter().position(|a| a == "-i").unwrap_or(0);
        assert_eq!(line[input + 1], "pipe:0");
        assert!(line[..input].windows(3).any(|w| w == ["-vn", "-sn", "-dn"]));
        assert!(line.windows(2).any(|w| w == ["-map", "0:a:2"]));
        assert_eq!(line.last().map(String::as_str), Some("pipe:1"));
    }

    #[test]
    fn a_span_decode_seeks_before_the_input_and_stops_after_its_duration() {
        let span = SpanSpec {
            audio_stream: 1,
            start_s: 12.3456,
            duration_s: 4.0,
        };
        let line: Vec<String> = Recipe::audio_span(&span)
            .command_line(None, None)
            .iter()
            .map(|s| s.to_string_lossy().into_owned())
            .collect();
        let input = line.iter().position(|a| a == "-i").unwrap_or(0);
        let seek = line.iter().position(|a| a == "-ss").unwrap_or(usize::MAX);
        assert!(seek < input, "-ss is an input option: {line:?}");
        assert_eq!(line[seek + 1], "12.346");
        let stop = line.iter().position(|a| a == "-t").unwrap_or(0);
        assert!(stop > input, "-t is an output option: {line:?}");
        assert_eq!(line[stop + 1], "4.000");
        assert!(line.windows(2).any(|w| w == ["-map", "0:a:1"]));
        let whole: Vec<String> = Recipe::audio_decode(1)
            .command_line(None, None)
            .iter()
            .map(|s| s.to_string_lossy().into_owned())
            .collect();
        assert!(!whole.iter().any(|a| a == "-ss" || a == "-t"));
    }

    #[test]
    fn the_thumbnail_chain_is_the_python_one() {
        let spec = ThumbnailSpec {
            seek_s: 1.0,
            sample_fps: 2,
            candidates: 20,
            black_percent: 98,
            max_dimension: 1280,
            quality: 75,
        };
        let line: Vec<String> = Recipe::thumbnail(&spec, true)
            .command_line(None, None)
            .iter()
            .map(|s| s.to_string_lossy().into_owned())
            .collect();
        let vf = line.iter().position(|a| a == "-vf").unwrap_or(0);
        assert_eq!(
            line[vf + 1],
            "fps=2,blackframe=amount=0:thresh=32,metadata=mode=select:key=lavfi.blackframe.pblack:value=98:function=less,thumbnail=n=20,scale=min(1280\\,iw):-1"
        );
        assert!(line.windows(2).any(|w| w == ["-ss", "1.000"]));
        assert!(line.windows(2).any(|w| w == ["-q:v", "75"]));
        let plain = Recipe::thumbnail(&spec, false).command_line(None, None);
        assert!(!format!("{plain:?}").contains("blackframe"));
    }

    fn text(line: Vec<OsString>) -> Vec<String> {
        line.iter()
            .map(|s| s.to_string_lossy().into_owned())
            .collect()
    }

    #[test]
    fn the_json_probe_is_an_ffprobe_line_without_ffmpeg_only_options() {
        let recipe = Recipe::probe_json();
        assert_eq!(recipe.tool(), Tool::Ffprobe);
        let line = text(recipe.command_line(None, None));
        assert_eq!(
            line,
            [
                "-hide_banner",
                "-i",
                "pipe:0",
                "-v",
                "error",
                "-of",
                "json",
                "-show_format",
                "-show_streams"
            ]
        );
    }

    #[test]
    fn the_wav_maps_one_stream_to_a_16k_mono_wav_file() {
        let recipe = Recipe::wav_16k_mono(1, 1 << 30);
        assert_eq!(recipe.output_suffix(), ".wav");
        let line = text(recipe.command_line(None, Some(Path::new("/o/output-x.wav"))));
        assert!(line.windows(2).any(|w| w == ["-map", "0:a:1"]));
        assert!(line.windows(2).any(|w| w == ["-ar", "16000"]));
        assert!(line.windows(2).any(|w| w == ["-f", "wav"]));
        assert_eq!(line[line.len() - 2..], ["-y", "/o/output-x.wav"]);
    }

    #[test]
    fn the_stitch_reads_a_concat_list_and_copies_or_reencodes() {
        let copy = StitchSpec::new("mp4", true, 1 << 30).expect("mp4 is an extension");
        let line = text(Recipe::stitch(&copy).command_line(
            Some(Path::new("/o/list.txt")),
            Some(Path::new("/o/output-x.mp4")),
        ));
        let input = line.iter().position(|a| a == "-i").unwrap_or(0);
        assert_eq!(
            line[..input],
            [
                "-hide_banner",
                "-nostdin",
                "-nostats",
                "-loglevel",
                "info",
                "-threads",
                "1",
                "-f",
                "concat",
                "-safe",
                "0"
            ]
        );
        assert!(line.windows(2).any(|w| w == ["-c", "copy"]));
        assert_eq!(Recipe::stitch(&copy).output_suffix(), ".mp4");
        let encode = StitchSpec::new("mkv", false, 1 << 30).expect("mkv is an extension");
        let line = text(Recipe::stitch(&encode).command_line(None, None));
        assert!(line.windows(2).any(|w| w == ["-c:v", "libx264"]));
        assert!(!line.iter().any(|a| a == "copy"));
    }

    #[test]
    fn a_stitch_extension_is_a_short_lowercase_word() {
        for bad in ["", "MP4", "mp.4", "mp4/../x", "toolongext", "m p4", "mp4\n"] {
            assert!(StitchSpec::new(bad, true, 1).is_none(), "{bad:?}");
        }
        assert!(StitchSpec::new("m4v", true, 1).is_some());
    }

    #[test]
    fn an_audio_export_maps_one_track_and_names_its_extension() {
        let line = |codec| {
            let spec = AudioExportSpec {
                audio_stream: 1,
                codec,
                max_bytes: 1 << 20,
            };
            let recipe = Recipe::audio_export(&spec);
            (
                text(recipe.command_line(None, Some(Path::new("/out/audio")))),
                recipe.output_suffix().to_owned(),
            )
        };
        let (mp3, suffix) = line(ExportCodec::Mp3);
        assert_eq!(suffix, ".mp3");
        assert!(mp3.windows(2).any(|w| w == ["-map", "0:a:1?"]));
        assert!(
            mp3.windows(4)
                .any(|w| w == ["-c:a", "libmp3lame", "-q:a", "2"])
        );
        assert!(mp3.contains(&"-vn".to_owned()));
        let (wav, suffix) = line(ExportCodec::Wav);
        assert_eq!(suffix, ".wav");
        assert!(wav.windows(2).any(|w| w == ["-c:a", "pcm_s16le"]));
        let (flac, suffix) = line(ExportCodec::Flac);
        assert_eq!(suffix, ".flac");
        assert!(flac.windows(2).any(|w| w == ["-c:a", "flac"]));
        let (copy, suffix) = line(ExportCodec::Copy("m4a"));
        assert_eq!(suffix, ".m4a");
        assert!(copy.windows(2).any(|w| w == ["-c:a", "copy"]));
    }

    #[test]
    fn a_subtitle_mux_reads_the_runner_written_file_as_its_second_input() {
        let spec = SubtitleMuxSpec {
            target: SubtitleTarget::Mkv,
            max_bytes: 1 << 20,
        };
        let recipe = Recipe::subtitle_mux(&spec, Path::new("/spool/subtitles-1.srt"));
        assert_eq!(recipe.output_suffix(), ".mkv");
        let line = text(recipe.command_line(None, Some(Path::new("/out/x.mkv"))));
        let inputs: Vec<&String> = line
            .iter()
            .enumerate()
            .filter(|(_, a)| *a == "-i")
            .map(|(i, _)| &line[i + 1])
            .collect();
        assert_eq!(inputs, ["pipe:0", "/spool/subtitles-1.srt"]);
        assert!(line.windows(2).any(|w| w == ["-c:s", "srt"]));
        assert!(line.windows(2).any(|w| w == ["-map", "1:0"]));
        let mp4 = SubtitleMuxSpec {
            target: SubtitleTarget::Mp4,
            ..spec
        };
        let line = text(Recipe::subtitle_mux(&mp4, Path::new("/s.srt")).command_line(None, None));
        assert!(line.windows(2).any(|w| w == ["-c:s", "mov_text"]));
    }
}
