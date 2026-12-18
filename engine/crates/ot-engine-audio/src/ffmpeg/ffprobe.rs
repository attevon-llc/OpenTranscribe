//! ffprobe's JSON (`-of json -show_format -show_streams`) as typed values.
//!
//! ffprobe prints most numbers as strings (`"duration": "10.020000"`, `"sample_rate": "48000"`)
//! and the rest as numbers, so every field is read by one tolerant accessor. The output is the
//! child's, never trusted: the number of streams and tags and the size of a tag are capped, and a
//! field of the wrong shape is absent rather than an error.

use std::collections::BTreeMap;

use serde_json::Value;

use super::log::StreamKind;

/// Streams kept.
const MAX_STREAMS: usize = 64;
/// Tags kept per container or stream.
const MAX_TAGS: usize = 128;
/// Bytes of one tag value kept.
const MAX_TAG_BYTES: usize = 2048;

/// One stream of the container.
#[derive(Debug, Clone, PartialEq)]
pub struct StreamInfo {
    /// ffprobe's container-wide index.
    pub index: u32,
    /// Audio, video, subtitle or other.
    pub kind: StreamKind,
    /// `codec_name` (`aac`, `h264`).
    pub codec: String,
    /// Sample rate of an audio stream, Hz.
    pub sample_rate: Option<u32>,
    /// Channels of an audio stream.
    pub channels: Option<u32>,
    /// Bits per sample of an audio stream, when it declares one.
    pub bits_per_sample: Option<u32>,
    /// Width of a video stream.
    pub width: Option<u32>,
    /// Height of a video stream.
    pub height: Option<u32>,
    /// Pixel format of a video stream (`yuv420p`, `yuv420p10le`): the playback route reads
    /// its bit depth.
    pub pix_fmt: Option<String>,
    /// The codec profile (`High`, `Main 10`, `LC`): the playback route names the codec with it
    /// (RFC 6381).
    pub profile: Option<String>,
    /// The codec level of a video stream (`41`, `120`); absent when ffprobe reports it unknown
    /// (`-99`, `FF_LEVEL_UNKNOWN`).
    pub level: Option<u32>,
    /// `r_frame_rate` of a video stream, frames per second.
    pub frame_rate: Option<f64>,
    /// Frames of a video stream, when the container counts them.
    pub frame_count: Option<u64>,
    /// The stream's own duration, seconds.
    pub duration_s: Option<f64>,
    /// The stream's bit rate, bits per second.
    pub bit_rate: Option<u64>,
    /// `disposition.default`.
    pub is_default: bool,
    /// `disposition.attached_pic`: a still picture attached to the file (an MP3's cover art), not
    /// a video track.
    pub is_attached_picture: bool,
    /// The display aspect ratio of a video stream, reduced (`16:9`): ffprobe's
    /// `display_aspect_ratio`, else the frame size scaled by the `sample_aspect_ratio`.
    pub display_aspect_ratio: Option<String>,
    /// The stream's tags (`language`, `title`).
    pub tags: BTreeMap<String, String>,
}

/// The container.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct MediaInfo {
    /// `format_name` (`mov,mp4,m4a,3gp,3g2,mj2`).
    pub format_name: String,
    /// `format_long_name` (`QuickTime / MOV`).
    pub format_long_name: Option<String>,
    /// Declared duration, seconds.
    pub duration_s: Option<f64>,
    /// Container bit rate, bits per second.
    pub bit_rate: Option<u64>,
    /// The container's tags (`creation_time`, `title`, `major_brand`).
    pub tags: BTreeMap<String, String>,
    /// The streams in container order.
    pub streams: Vec<StreamInfo>,
}

impl MediaInfo {
    /// The `n`th audio stream (`-map 0:a:N`).
    pub fn audio(&self, n: u32) -> Option<&StreamInfo> {
        self.streams
            .iter()
            .filter(|s| s.kind == StreamKind::Audio)
            .nth(n as usize)
    }

    /// The ISO-BMFF major brand, when the container declares one.
    pub fn major_brand(&self) -> Option<&str> {
        self.tags.get("major_brand").map(String::as_str)
    }

    /// What two parts of one recording must share for a stream copy to join them: the first
    /// video stream's codec and size and the first audio stream's codec and rate (v0.7.0's
    /// `_probe_stream_signature`).
    pub fn stitch_signature(&self) -> (String, String) {
        let first = |kind| self.streams.iter().find(|s| s.kind == kind);
        let video = first(StreamKind::Video)
            .map(|s| {
                format!(
                    "{}:{}x{}",
                    s.codec,
                    s.width.unwrap_or_default(),
                    s.height.unwrap_or_default()
                )
            })
            .unwrap_or_default();
        let audio = first(StreamKind::Audio)
            .map(|s| format!("{}:{}", s.codec, s.sample_rate.unwrap_or_default()))
            .unwrap_or_default();
        (video, audio)
    }
}

/// Why the output is not a probe.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub(crate) enum ParseError {
    /// Not JSON.
    #[error("ffprobe printed no JSON")]
    NotJson,
    /// JSON without a `format` object: ffprobe found no container.
    #[error("ffprobe found no container")]
    NoFormat,
}

fn number(value: &Value) -> Option<f64> {
    let n = match value {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse().ok(),
        _ => None,
    }?;
    n.is_finite().then_some(n)
}

#[expect(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    clippy::cast_precision_loss,
    reason = "checked to be a whole number in range"
)]
fn whole(value: Option<&Value>) -> Option<u64> {
    let n = number(value?)?;
    (n >= 0.0 && n.fract() == 0.0 && n < u64::MAX as f64).then_some(n as u64)
}

fn small(value: Option<&Value>) -> Option<u32> {
    whole(value).and_then(|n| u32::try_from(n).ok())
}

fn text(value: Option<&Value>) -> Option<String> {
    value
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
}

/// A frame rate: `30000/1001`, `24/1` or `25`. `0/0` (no rate) is absent.
fn rate(value: Option<&Value>) -> Option<f64> {
    let raw = value?.as_str()?.trim();
    let (num, den) = raw.split_once('/').unwrap_or((raw, "1"));
    let (num, den) = (num.parse::<f64>().ok()?, den.parse::<f64>().ok()?);
    let fps = num / den;
    (den != 0.0 && fps.is_finite() && fps > 0.0).then_some(fps)
}

/// A ratio ffprobe prints as `W:H`; `0:1`, `N/A` and anything that is not two positive whole
/// numbers are absent (ffprobe's way of saying it does not know).
fn ratio(value: Option<&Value>) -> Option<(u64, u64)> {
    let (num, den) = value?.as_str()?.split_once(':')?;
    let (num, den) = (
        num.trim().parse::<u64>().ok()?,
        den.trim().parse::<u64>().ok()?,
    );
    (num > 0 && den > 0).then_some((num, den))
}

fn gcd(a: u64, b: u64) -> u64 {
    if b == 0 { a } else { gcd(b, a % b) }
}

/// The display aspect ratio of a video stream as `W:H`, reduced: the container's own
/// `display_aspect_ratio`, else the pixel size times the `sample_aspect_ratio` (square pixels
/// when the stream gives none). `None` when the picture has no size, whatever the container
/// says.
fn display_aspect_ratio(value: &Value) -> Option<String> {
    let (width, height) = (
        whole(value.get("width")).filter(|w| *w > 0)?,
        whole(value.get("height")).filter(|h| *h > 0)?,
    );
    let (num, den) = ratio(value.get("display_aspect_ratio")).or_else(|| {
        let (sar_num, sar_den) = ratio(value.get("sample_aspect_ratio")).unwrap_or((1, 1));
        Some((width.checked_mul(sar_num)?, height.checked_mul(sar_den)?))
    })?;
    let divisor = gcd(num, den);
    Some(format!("{}:{}", num / divisor, den / divisor))
}

fn tags(value: Option<&Value>) -> BTreeMap<String, String> {
    let Some(Value::Object(map)) = value else {
        return BTreeMap::new();
    };
    map.iter()
        .take(MAX_TAGS)
        .filter_map(|(k, v)| {
            let text = match v {
                Value::String(s) => s.clone(),
                Value::Number(n) => n.to_string(),
                _ => return None,
            };
            Some((k.clone(), truncate(text)))
        })
        .collect()
}

fn truncate(mut text: String) -> String {
    if text.len() > MAX_TAG_BYTES {
        let mut end = MAX_TAG_BYTES;
        while !text.is_char_boundary(end) {
            end -= 1;
        }
        text.truncate(end);
    }
    text
}

/// A `disposition` flag ffprobe prints as `0` or `1`.
fn disposition(stream: &Value, flag: &str) -> bool {
    stream
        .get("disposition")
        .and_then(|d| d.get(flag))
        .and_then(Value::as_i64)
        == Some(1)
}

fn stream(value: &Value) -> StreamInfo {
    let kind = match value.get("codec_type").and_then(Value::as_str) {
        Some("audio") => StreamKind::Audio,
        Some("video") => StreamKind::Video,
        Some("subtitle") => StreamKind::Subtitle,
        _ => StreamKind::Other,
    };
    let is_video = kind == StreamKind::Video;
    StreamInfo {
        index: small(value.get("index")).unwrap_or_default(),
        kind,
        codec: text(value.get("codec_name")).unwrap_or_default(),
        sample_rate: small(value.get("sample_rate")),
        channels: small(value.get("channels")),
        bits_per_sample: small(value.get("bits_per_sample"))
            .filter(|b| *b > 0)
            .or_else(|| small(value.get("bits_per_raw_sample")).filter(|b| *b > 0)),
        width: small(value.get("width")).filter(|w| is_video && *w > 0),
        height: small(value.get("height")).filter(|h| is_video && *h > 0),
        pix_fmt: text(value.get("pix_fmt")).filter(|_| is_video),
        profile: text(value.get("profile")),
        level: small(value.get("level")).filter(|_| is_video),
        frame_rate: rate(value.get("r_frame_rate")).filter(|_| is_video),
        frame_count: whole(value.get("nb_frames")).filter(|n| is_video && *n > 0),
        duration_s: value.get("duration").and_then(number),
        bit_rate: whole(value.get("bit_rate")),
        is_default: disposition(value, "default"),
        is_attached_picture: disposition(value, "attached_pic"),
        display_aspect_ratio: display_aspect_ratio(value).filter(|_| is_video),
        tags: tags(value.get("tags")),
    }
}

/// Parses ffprobe's JSON.
///
/// # Errors
/// [`ParseError`] when the bytes are not JSON or hold no `format` object.
pub(crate) fn parse(bytes: &[u8]) -> Result<MediaInfo, ParseError> {
    let root: Value = serde_json::from_slice(bytes).map_err(|_| ParseError::NotJson)?;
    let format = root.get("format").ok_or(ParseError::NoFormat)?;
    Ok(MediaInfo {
        format_name: text(format.get("format_name")).ok_or(ParseError::NoFormat)?,
        format_long_name: text(format.get("format_long_name")),
        duration_s: format
            .get("duration")
            .and_then(number)
            .filter(|d| *d >= 0.0),
        bit_rate: whole(format.get("bit_rate")),
        tags: tags(format.get("tags")),
        streams: root
            .get("streams")
            .and_then(Value::as_array)
            .map(|all| all.iter().take(MAX_STREAMS).map(stream).collect())
            .unwrap_or_default(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const SAMPLE: &str = r#"{
      "streams": [
        {"index": 0, "codec_name": "h264", "codec_type": "video", "width": 1920, "height": 1080,
         "pix_fmt": "yuv420p10le", "profile": "High 10", "level": 41,
         "r_frame_rate": "30000/1001", "nb_frames": "300", "duration": "10.010000",
         "disposition": {"default": 1}, "tags": {"language": "und"}},
        {"index": 1, "codec_name": "aac", "codec_type": "audio", "sample_rate": "48000",
         "profile": "LC",
         "channels": 2, "bits_per_sample": 0, "bits_per_raw_sample": "16",
         "r_frame_rate": "0/0", "disposition": {"default": 0},
         "tags": {"language": "por", "title": "Comentário"}}
      ],
      "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "format_long_name": "QuickTime / MOV",
        "duration": "10.024000", "bit_rate": "1500000",
        "tags": {"major_brand": "isom", "creation_time": "2023-12-25T14:30:45.000000Z"}}
    }"#;

    #[test]
    fn the_container_streams_and_tags_are_read() {
        let probe = parse(SAMPLE.as_bytes()).unwrap();
        assert_eq!(probe.format_name, "mov,mp4,m4a,3gp,3g2,mj2");
        assert_eq!(probe.format_long_name.as_deref(), Some("QuickTime / MOV"));
        assert_eq!(probe.duration_s, Some(10.024));
        assert_eq!(probe.bit_rate, Some(1_500_000));
        assert_eq!(
            probe.tags.get("creation_time").map(String::as_str),
            Some("2023-12-25T14:30:45.000000Z")
        );
        let [video, audio] = &probe.streams[..] else {
            panic!("two streams");
        };
        assert_eq!(video.kind, StreamKind::Video);
        assert_eq!((video.width, video.height), (Some(1920), Some(1080)));
        assert_eq!(video.pix_fmt.as_deref(), Some("yuv420p10le"));
        assert_eq!(audio.pix_fmt, None);
        assert_eq!(video.profile.as_deref(), Some("High 10"));
        assert_eq!(video.level, Some(41));
        assert_eq!(audio.profile.as_deref(), Some("LC"));
        assert_eq!(audio.level, None);
        assert!(!video.is_attached_picture);
        assert!((video.frame_rate.unwrap() - 29.97).abs() < 0.01);
        assert_eq!(video.frame_count, Some(300));
        assert!(video.is_default);
        assert_eq!(audio.kind, StreamKind::Audio);
        assert_eq!((audio.sample_rate, audio.channels), (Some(48_000), Some(2)));
        assert_eq!(audio.bits_per_sample, Some(16));
        assert_eq!(audio.frame_rate, None);
        assert_eq!(audio.tags.get("language").map(String::as_str), Some("por"));
        assert!(!audio.is_default);
    }

    #[test]
    fn a_stitch_signature_names_the_first_video_and_audio_stream() {
        let probe = parse(SAMPLE.as_bytes()).unwrap();
        assert_eq!(
            probe.stitch_signature(),
            ("h264:1920x1080".to_owned(), "aac:48000".to_owned())
        );
        assert_eq!(probe.major_brand(), Some("isom"));
        assert_eq!(probe.audio(0).map(|a| a.index), Some(1));
        assert!(probe.audio(1).is_none());
    }

    #[test]
    fn missing_or_odd_fields_are_absent_not_errors() {
        let probe = parse(
            br#"{"streams":[{"index":0,"codec_type":"audio","sample_rate":"N/A","channels":"x"},
                            {"codec_type":"data"}],
                 "format":{"format_name":"wav","duration":"N/A"}}"#,
        )
        .unwrap();
        assert_eq!(probe.duration_s, None);
        assert_eq!(probe.streams[0].sample_rate, None);
        assert_eq!(probe.streams[0].channels, None);
        assert_eq!(probe.streams[1].kind, StreamKind::Other);
        assert_eq!(probe.streams[1].codec, "");
    }

    #[test]
    fn cover_art_is_marked_and_an_unknown_level_is_absent() {
        let probe = parse(
            br#"{"streams":[{"index":0,"codec_type":"audio","codec_name":"mp3"},
                            {"index":1,"codec_type":"video","codec_name":"mjpeg",
                             "profile":"Baseline","level":-99,
                             "disposition":{"default":0,"attached_pic":1}}],
                 "format":{"format_name":"mp3"}}"#,
        )
        .unwrap();
        let cover = &probe.streams[1];
        assert!(cover.is_attached_picture);
        assert_eq!(cover.level, None, "ffprobe's -99 is FF_LEVEL_UNKNOWN");
        assert!(!probe.streams[0].is_attached_picture);
    }

    fn aspect_of(stream: &str) -> Option<String> {
        let json = format!(
            r#"{{"streams":[{stream}],"format":{{"format_name":"mov,mp4,m4a,3gp,3g2,mj2"}}}}"#
        );
        parse(json.as_bytes())
            .unwrap()
            .streams
            .remove(0)
            .display_aspect_ratio
    }

    #[test]
    fn the_display_aspect_ratio_is_the_containers_or_the_frame_scaled_by_the_pixel_shape() {
        // The container states it.
        assert_eq!(
            aspect_of(
                r#"{"codec_type":"video","width":1920,"height":1080,"display_aspect_ratio":"16:9"}"#
            )
            .as_deref(),
            Some("16:9")
        );
        // It states it unreduced.
        assert_eq!(
            aspect_of(
                r#"{"codec_type":"video","width":1,"height":1,"display_aspect_ratio":"1280:720"}"#
            )
            .as_deref(),
            Some("16:9")
        );
        // It states nothing (`0:1`, `N/A`, absent): square pixels.
        for unknown in [r#""0:1""#, r#""N/A""#] {
            let stream = format!(
                r#"{{"codec_type":"video","width":1920,"height":1080,"display_aspect_ratio":{unknown},"sample_aspect_ratio":{unknown}}}"#
            );
            assert_eq!(aspect_of(&stream).as_deref(), Some("16:9"), "{unknown}");
        }
        // Anamorphic PAL: 720x576 with 16:15 pixels is 4:3 on screen.
        assert_eq!(
            aspect_of(
                r#"{"codec_type":"video","width":720,"height":576,"display_aspect_ratio":"0:1","sample_aspect_ratio":"16:15"}"#
            )
            .as_deref(),
            Some("4:3")
        );
    }

    #[test]
    fn only_a_video_stream_with_a_size_has_a_display_aspect_ratio() {
        assert_eq!(
            aspect_of(r#"{"codec_type":"audio","display_aspect_ratio":"16:9"}"#),
            None
        );
        assert_eq!(aspect_of(r#"{"codec_type":"video"}"#), None);
        assert_eq!(
            aspect_of(r#"{"codec_type":"video","width":0,"height":0}"#),
            None
        );
        assert_eq!(
            aspect_of(r#"{"codec_type":"video","display_aspect_ratio":"16:9"}"#),
            None,
            "a container's ratio without a picture size"
        );
        assert_eq!(
            aspect_of(
                r#"{"codec_type":"video","width":0,"height":0,"display_aspect_ratio":"4:3"}"#
            ),
            None
        );
    }

    #[test]
    fn a_quicktime_location_tag_comes_through_with_the_container_tags() {
        let probe = parse(
            br#"{"streams":[],"format":{"format_name":"mov,mp4,m4a,3gp,3g2,mj2","tags":{
                "com.apple.quicktime.location.ISO6709":"+37.3861-122.0839+012.345/",
                "location":"+37.3861-122.0839/"}}}"#,
        )
        .unwrap();
        assert_eq!(
            probe
                .tags
                .get("com.apple.quicktime.location.ISO6709")
                .map(String::as_str),
            Some("+37.3861-122.0839+012.345/")
        );
        assert_eq!(
            probe.tags.get("location").map(String::as_str),
            Some("+37.3861-122.0839/")
        );
    }

    #[test]
    fn output_that_is_no_probe_is_refused() {
        assert_eq!(parse(b"not json"), Err(ParseError::NotJson));
        assert_eq!(parse(b"{}"), Err(ParseError::NoFormat));
        assert_eq!(parse(br#"{"format":{}}"#), Err(ParseError::NoFormat));
    }

    #[test]
    fn a_hostile_probe_is_bounded() {
        let streams: Vec<String> = (0..500)
            .map(|i| format!(r#"{{"index":{i},"codec_type":"data"}}"#))
            .collect();
        let tags: Vec<String> = (0..500).map(|i| format!(r#""t{i}":"v""#)).collect();
        let long = "é".repeat(5000);
        let json = format!(
            r#"{{"streams":[{}],"format":{{"format_name":"x","tags":{{{},"long":"{long}"}}}}}}"#,
            streams.join(","),
            tags.join(",")
        );
        let probe = parse(json.as_bytes()).unwrap();
        assert_eq!(probe.streams.len(), MAX_STREAMS);
        assert!(probe.tags.len() <= MAX_TAGS);
        assert!(probe.tags.values().all(|v| v.len() <= MAX_TAG_BYTES));
    }
}
