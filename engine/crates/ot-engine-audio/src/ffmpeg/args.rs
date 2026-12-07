//! Typed ffmpeg command lines. Nothing here takes a string from a caller: every value is a number,
//! an enum or a path the runner chose.

use std::ffi::OsString;
use std::path::Path;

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
    pub(crate) input_options: Vec<OsString>,
    pub(crate) output_options: Vec<OsString>,
    pub(crate) output: OutputKind,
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
        Self::pcm_decode(audio_stream, None)
    }

    /// The same decode of only `[start_s, start_s + duration_s)` of the stream: `-ss` before the
    /// input (ffmpeg's accurate seek, which decodes and discards up to the start, so a piped
    /// input is read to that point) and `-t` after it, which ends the output at the duration.
    /// The samples are those of the whole-file decode over that range, from the same decoder,
    /// downmix and resampler.
    pub fn audio_span(span: &SpanSpec) -> Self {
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
        Self {
            input_options,
            output_options,
            output: OutputKind::Stdout,
        }
    }

    /// Reads the input's header and stops (ffmpeg then exits with "At least one output file
    /// must be specified"; the caller reads the log).
    pub fn probe() -> Self {
        Self {
            input_options: Vec::new(),
            output_options: Vec::new(),
            output: OutputKind::None,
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
        Self {
            input_options,
            output_options,
            output: OutputKind::Stdout,
        }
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
        Self {
            input_options: Vec::new(),
            output_options,
            output: OutputKind::File {
                max_bytes: spec.max_bytes,
            },
        }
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
        args.push(input.map_or_else(|| OsString::from("pipe:0"), |p| p.as_os_str().to_owned()));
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
}
