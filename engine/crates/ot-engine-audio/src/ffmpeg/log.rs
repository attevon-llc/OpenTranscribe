//! What the child's stderr says: the input dump, the stream mapping, and the last lines.
//!
//! ffmpeg prints, at `-loglevel info`, `Input #0, <demuxers>, from ...`, a `Duration:` line, one
//! `Stream #0:N...: <Kind>: <codec>` line per stream, then `Stream mapping:` with one
//! `Stream #0:N -> #0:M (<decoder> (...) -> ...)` line per mapped stream, then `Output #0`. The
//! header is complete at `Output #0`. Lines are capped and only the last [`TAIL_LINES`] are kept,
//! so a hostile input cannot grow the parent's memory through the log.

use std::collections::VecDeque;

/// Lines of stderr kept for classifying a failure.
pub const TAIL_LINES: usize = 48;
/// Bytes of one line kept.
pub const MAX_LINE: usize = 512;
/// Streams of the input dump kept.
const MAX_STREAMS: usize = 64;

/// The kind of an input stream.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StreamKind {
    /// Audio.
    Audio,
    /// Video.
    Video,
    /// Subtitle.
    Subtitle,
    /// Data, attachment or unknown.
    Other,
}

/// One input stream.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct InputStream {
    /// Its kind.
    pub kind: StreamKind,
    /// The codec name ffmpeg printed (`aac`, `h264`).
    pub codec: String,
    /// Sample rate of an audio stream, Hz.
    pub sample_rate: Option<u32>,
    /// Channels of an audio stream.
    pub channels: Option<u32>,
    /// Pixel format of a video stream (`yuv420p`, `yuv420p10le`): the field after the codec.
    pub pix_fmt: Option<String>,
    /// Width and height of a video stream, pixels: the `1920x1080` field after the pixel format.
    pub resolution: Option<(u32, u32)>,
}

/// One mapped stream and the decoder opened for it (`copy` for a stream copy).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Mapped {
    /// Index of the input stream (`#0:N`).
    pub input_stream: usize,
    /// The decoder name.
    pub decoder: String,
}

/// The parsed header.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Header {
    /// The demuxer names (`mov,mp4,m4a,...`).
    pub container: String,
    /// The duration the container declares.
    pub duration_s: Option<f64>,
    /// The ISO-BMFF `major_brand` the container declares.
    pub major_brand: Option<String>,
    /// The input streams in order.
    pub streams: Vec<InputStream>,
    /// The mapped streams.
    pub mapped: Vec<Mapped>,
}

impl Header {
    /// Number of audio streams in the input.
    pub fn audio_streams(&self) -> u32 {
        let n = self
            .streams
            .iter()
            .filter(|s| s.kind == StreamKind::Audio)
            .count();
        u32::try_from(n).unwrap_or(u32::MAX)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Section {
    Preamble,
    Input,
    Mapping,
    Done,
}

/// Parses the child's stderr line by line.
#[derive(Debug, Clone)]
pub struct LogParser {
    section: Section,
    header: Header,
    tail: VecDeque<String>,
}

impl Default for LogParser {
    fn default() -> Self {
        Self {
            section: Section::Preamble,
            header: Header::default(),
            tail: VecDeque::with_capacity(TAIL_LINES),
        }
    }
}

impl LogParser {
    /// Takes one line (without its terminator). Returns `true` when this line completed the
    /// header.
    pub fn push(&mut self, raw: &str) -> bool {
        let line = truncate(raw, MAX_LINE);
        if self.tail.len() == TAIL_LINES {
            self.tail.pop_front();
        }
        self.tail.push_back(line.to_owned());
        let trimmed = line.trim_start();
        match self.section {
            Section::Preamble | Section::Input if line.starts_with("Input #0, ") => {
                self.section = Section::Input;
                self.header.container = line
                    .trim_start_matches("Input #0, ")
                    .split(", from ")
                    .next()
                    .unwrap_or_default()
                    .to_owned();
            }
            Section::Input if trimmed.starts_with("Duration: ") => {
                self.header.duration_s = trimmed
                    .trim_start_matches("Duration: ")
                    .split(',')
                    .next()
                    .and_then(parse_clock);
            }
            Section::Input
                if self.header.streams.is_empty()
                    && self.header.major_brand.is_none()
                    && trimmed.starts_with("major_brand") =>
            {
                // Only the padding after the colon goes: a brand is four characters and
                // ffprobe reports `M4A ` with its trailing space.
                self.header.major_brand = trimmed
                    .split_once(": ")
                    .map(|(_, v)| v.to_owned())
                    .filter(|v| !v.is_empty());
            }
            Section::Input if trimmed.starts_with("Stream #0:") => {
                if self.header.streams.len() < MAX_STREAMS {
                    self.header.streams.push(input_stream(trimmed));
                }
            }
            Section::Input | Section::Preamble if line.starts_with("Stream mapping:") => {
                self.section = Section::Mapping;
            }
            Section::Mapping if trimmed.starts_with("Stream #0:") => {
                if let Some(mapped) = mapping(trimmed) {
                    self.header.mapped.push(mapped);
                }
            }
            Section::Mapping if line.starts_with("Output #") => {
                self.section = Section::Done;
                return true;
            }
            _ => {}
        }
        false
    }

    /// The header, once complete.
    pub fn header(&self) -> Option<&Header> {
        (self.section == Section::Done).then_some(&self.header)
    }

    /// The input dump so far, complete or not (a failure before the mapping still listed the
    /// streams).
    pub fn partial_header(&self) -> &Header {
        &self.header
    }

    /// Whether any kept line contains `needle`.
    pub fn mentions(&self, needle: &str) -> bool {
        self.tail.iter().any(|l| l.contains(needle))
    }

    /// Whether any kept line contains `needle`, ignoring ASCII case.
    pub fn mentions_lowercase(&self, needle: &str) -> bool {
        self.tail
            .iter()
            .any(|l| l.to_ascii_lowercase().contains(needle))
    }
}

fn truncate(s: &str, max: usize) -> &str {
    if s.len() <= max {
        return s;
    }
    let mut end = max;
    while !s.is_char_boundary(end) {
        end -= 1;
    }
    &s[..end]
}

/// `HH:MM:SS.ss`; `N/A` is `None`.
fn parse_clock(s: &str) -> Option<f64> {
    let mut parts = s.trim().split(':');
    let h: f64 = parts.next()?.parse().ok()?;
    let m: f64 = parts.next()?.parse().ok()?;
    let sec: f64 = parts.next()?.parse().ok()?;
    Some(h * 3600.0 + m * 60.0 + sec)
}

/// `Stream #0:1[0x2](und): Audio: aac (LC) ...`.
fn input_stream(line: &str) -> InputStream {
    let after = line.split_once("): ").map(|(_, rest)| rest).or_else(|| {
        // No language/id suffix: `Stream #0:0: Audio: ...`.
        line.trim_start_matches("Stream #0:")
            .split_once(": ")
            .map(|(_, rest)| rest)
    });
    let (kind, rest) = after.and_then(|a| a.split_once(": ")).unwrap_or(("", ""));
    let kind = match kind {
        "Audio" => StreamKind::Audio,
        // Cover art (an MP3, M4A or FLAC picture) is a video stream to ffmpeg; it is no picture
        // to show or decode, as ffprobe's `attached_pic` disposition said to v0.7.0.
        "Video" if rest.contains("(attached pic)") => StreamKind::Other,
        "Video" => StreamKind::Video,
        "Subtitle" => StreamKind::Subtitle,
        _ => StreamKind::Other,
    };
    let codec = rest.split([' ', ',']).next().unwrap_or_default().to_owned();
    let fields: Vec<&str> = rest.split(", ").map(str::trim).collect();
    let (sample_rate, channels) = if kind == StreamKind::Audio {
        let rate = fields
            .iter()
            .find_map(|f| f.strip_suffix(" Hz"))
            .and_then(|r| r.parse().ok());
        // The field after the sample rate is the channel layout.
        let layout = fields
            .iter()
            .position(|f| f.ends_with(" Hz"))
            .and_then(|i| fields.get(i + 1))
            .copied();
        (rate, layout.and_then(channel_count))
    } else {
        (None, None)
    };
    // `yuv420p`, or `yuv420p(tv, bt709, progressive)`, whose own commas split it further.
    let pix_fmt = (kind == StreamKind::Video)
        .then(|| fields.get(1))
        .flatten()
        .map(|f| f.split('(').next().unwrap_or_default())
        .filter(|f| {
            !f.is_empty()
                && f.bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
        })
        .map(str::to_owned);
    let resolution = (kind == StreamKind::Video)
        .then(|| fields.iter().skip(2).find_map(|f| resolution_of(f)))
        .flatten();
    InputStream {
        kind,
        codec,
        sample_rate,
        channels,
        pix_fmt,
        resolution,
    }
}

/// `1920x1080` of the field `1920x1080 [SAR 1:1 DAR 16:9]` (ffmpeg prints the size after the
/// pixel format, optionally followed by the aspect ratios).
fn resolution_of(field: &str) -> Option<(u32, u32)> {
    let (w, h) = field.split_whitespace().next()?.split_once('x')?;
    Some((w.parse().ok()?, h.parse().ok()?))
}

/// Channels of an ffmpeg channel-layout name (`mono`, `stereo`, `5.1(side)`, `3 channels`).
fn channel_count(layout: &str) -> Option<u32> {
    let name = layout.split('(').next().unwrap_or_default().trim();
    if let Some(n) = name.strip_suffix(" channels") {
        return n.trim().parse().ok();
    }
    Some(match name {
        "mono" => 1,
        "stereo" | "downmix" => 2,
        "2.1" | "3.0" => 3,
        "3.1" | "4.0" | "quad" => 4,
        "4.1" | "5.0" => 5,
        "5.1" | "6.0" | "hexagonal" => 6,
        "6.1" | "7.0" => 7,
        "7.1" | "octagonal" => 8,
        _ => return None,
    })
}

/// `Stream #0:1 -> #0:0 (aac (native) -> pcm_s16le (native))` or `... (copy)`.
fn mapping(line: &str) -> Option<Mapped> {
    let rest = line.strip_prefix("Stream #0:")?;
    let digits: String = rest.chars().take_while(char::is_ascii_digit).collect();
    let input_stream = digits.parse().ok()?;
    let inner = rest.split_once('(')?.1;
    let decoder = inner
        .split([' ', ')'])
        .next()
        .unwrap_or_default()
        .to_owned();
    Some(Mapped {
        input_stream,
        decoder,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const DUMP: &str = "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'pipe:0':
  Metadata:
    major_brand     : isom
  Duration: 00:01:02.50, start: 0.000000, bitrate: N/A
  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p, 160x120
    Metadata:
      handler_name    : VideoHandler
  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6134706D), 44100 Hz, mono, fltp
  Stream #0:2: Audio: opus, 48000 Hz, stereo, fltp
  Stream #0:3[0x4](und): Video: hevc (Main 10) (hvc1 / 0x31637668), yuv420p10le(tv, bt2020nc/bt2020/smpte2084, progressive), 3840x2160
  Stream #0:4: Video: mjpeg (Baseline), yuvj420p(pc), 300x300, 90k tbr, 90k tbn (attached pic)
Stream mapping:
  Stream #0:1 -> #0:0 (aac (native) -> pcm_s16le (native))
Output #0, s16le, to 'pipe:1':";

    #[test]
    fn the_size_follows_the_pixel_format_even_with_colour_fields_and_aspect_ratios() {
        let line = "Stream #0:0[0x1](eng): Video: h264 (High), yuv420p(tv, bt709, progressive), 1920x1080 [SAR 1:1 DAR 16:9], 25 fps, 25 tbr";
        assert_eq!(input_stream(line).resolution, Some((1920, 1080)));
        let none = "Stream #0:0: Video: h264, yuv420p, 25 fps";
        assert_eq!(input_stream(none).resolution, None);
    }

    #[test]
    fn the_header_lists_streams_and_the_one_decoder_opened() {
        let mut log = LogParser::default();
        let done: Vec<bool> = DUMP.lines().map(|l| log.push(l)).collect();
        assert_eq!(done.iter().filter(|d| **d).count(), 1);
        let header = log.header().cloned().unwrap_or_default();
        assert_eq!(header.container, "mov,mp4,m4a,3gp,3g2,mj2");
        assert_eq!(header.duration_s, Some(62.5));
        assert_eq!(header.audio_streams(), 2);
        assert_eq!(header.streams[0].kind, StreamKind::Video);
        assert_eq!(header.streams[2].codec, "opus");
        assert_eq!(header.major_brand.as_deref(), Some("isom"));
        assert_eq!(
            (header.streams[1].sample_rate, header.streams[1].channels),
            (Some(44_100), Some(1))
        );
        assert_eq!(header.streams[2].channels, Some(2));
        assert_eq!(header.streams[0].pix_fmt.as_deref(), Some("yuv420p"));
        assert_eq!(header.streams[3].pix_fmt.as_deref(), Some("yuv420p10le"));
        assert_eq!(header.streams[1].pix_fmt, None, "audio has none");
        assert_eq!(header.streams[0].resolution, Some((160, 120)));
        assert_eq!(header.streams[3].resolution, Some((3840, 2160)));
        assert_eq!(header.streams[1].resolution, None, "audio has none");
        assert_eq!(
            header.streams[4].kind,
            StreamKind::Other,
            "cover art is no video"
        );
        assert_eq!(channel_count("5.1(side)"), Some(6));
        assert_eq!(channel_count("3 channels"), Some(3));
        assert_eq!(
            header.mapped,
            vec![Mapped {
                input_stream: 1,
                decoder: "aac".into()
            }]
        );
    }

    #[test]
    fn lines_and_the_tail_are_bounded() {
        let mut log = LogParser::default();
        for _ in 0..1000 {
            log.push(&"x".repeat(10_000));
        }
        assert_eq!(log.tail.len(), TAIL_LINES);
        assert!(log.tail.iter().all(|l| l.len() == MAX_LINE));
        assert!(log.header().is_none());
    }
}
