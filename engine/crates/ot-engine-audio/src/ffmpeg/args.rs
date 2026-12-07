//! Typed ffmpeg command lines. Nothing here takes a string from a caller: every value is a number,
//! an enum or a path the runner chose.

use std::ffi::OsString;
use std::path::Path;

/// Which binary of the pinned build a recipe runs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Tool {
    /// `ffmpeg`.
    Ffmpeg,
    /// `ffprobe`, next to it in the same `bin` directory.
    Ffprobe,
}

/// Where the child's output goes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OutputKind {
    /// No output: the child only reads the input and prints its header (a probe).
    None,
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

    /// The extension.
    pub fn extension(&self) -> &str {
        &self.extension
    }
}

/// What to run, without the input and output locations (the runner supplies those).
#[derive(Debug, Clone)]
pub struct Recipe {
    pub(crate) tool: Tool,
    pub(crate) input_options: Vec<OsString>,
    pub(crate) output_options: Vec<OsString>,
    pub(crate) output: OutputKind,
    pub(crate) output_suffix: String,
}

fn strings(items: &[&str]) -> Vec<OsString> {
    items.iter().map(OsString::from).collect()
}

impl Recipe {
    /// Decodes audio stream `audio_stream` (`-map 0:a:N`, the numbering `audio_processor` used) to
    /// s16le 16 kHz mono on stdout. Video, subtitle and data streams are discarded at the demuxer
    /// (`-vn -sn -dn` as input options) and never mapped, so no decoder but the one audio
    /// decoder is opened (plan §3.11.2).
    pub fn audio_decode(audio_stream: u32) -> Self {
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
            "s16le",
        ]));
        Self::ffmpeg(
            strings(&["-vn", "-sn", "-dn"]),
            output_options,
            OutputKind::Stdout,
        )
    }

    /// Reads the input's header and stops (ffmpeg then exits with "At least one output file
    /// must be specified"; the caller reads the log).
    pub fn probe() -> Self {
        Self::ffmpeg(Vec::new(), Vec::new(), OutputKind::None)
    }

    /// The container header as JSON on stdout (`ffprobe -show_format -show_streams`): format,
    /// tags, and every stream with its dimensions, rates and tags.
    pub fn probe_json() -> Self {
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
        }
    }

    /// Audio stream `audio_stream` as a 16 kHz mono s16 WAV file: the recording the
    /// diarization and cloud providers read. Same stream selection and discarded streams as
    /// [`Recipe::audio_decode`].
    pub fn wav_16k_mono(audio_stream: u32, max_bytes: u64) -> Self {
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

    /// The parts listed in the input file, joined by the concat demuxer: every stream copied, or
    /// re-encoded to H.264 and AAC when the parts differ (v0.7.0's `stitch_files`).
    pub fn stitch(spec: &StitchSpec) -> Self {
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

    fn ffmpeg(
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
        }
    }

    /// One thumbnail as WebP on stdout: the filter chain of v0.7.0's `services/thumbnail.py`
    /// (sample at `fps`, optionally drop frames at least `black_percent` % black, take the most
    /// representative of `candidates` frames, scale the longest edge down to `max_dimension`,
    /// never up), from `seek_s` seconds in.
    pub fn thumbnail(spec: &ThumbnailSpec, skip_black: bool) -> Self {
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
    pub fn rendition(spec: &RenditionSpec) -> Self {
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
    pub fn tool(&self) -> Tool {
        self.tool
    }

    /// The suffix of the output file (`.wav`), empty when the muxer is chosen by `-f`.
    pub fn output_suffix(&self) -> &str {
        &self.output_suffix
    }

    /// The output kind.
    pub fn output(&self) -> OutputKind {
        self.output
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
            (OutputKind::None, _) => {}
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
}
