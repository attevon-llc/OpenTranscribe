//! Media operations on the runner besides a whole-recording decode: probe, thumbnail, playback
//! rendition, WAV, audio export, subtitle mux, stitch, and the decode of one span.
//!
//! Each is one recipe run in the sandboxed child, with its failure classified the way the decode
//! classifies (`decode::classify`), so a user sees the same sentence whichever operation met the
//! broken file.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use tokio::io::AsyncReadExt as _;

use super::args::{
    AudioExportSpec, ExportCodec, Recipe, RenditionSpec, SpanSpec, StitchSpec, SubtitleMuxSpec,
    ThumbnailSpec,
};
use super::decode::classify;
use super::ffprobe::parse;
pub use super::ffprobe::{MediaInfo, StreamInfo};
use super::log::StreamKind;
use super::runner::{Ended, Limits, Runner, Running, StartError};
use crate::errors::DecodeError;
use crate::metrics::FailureReason;
use crate::source::MediaSource;
use crate::spool::SpoolError;

/// Largest thumbnail read from the child, bytes.
pub(crate) const MAX_THUMBNAIL_BYTES: usize = 8 << 20;

/// Largest ffprobe output read from the child, bytes.
pub(crate) const MAX_PROBE_BYTES: usize = 4 << 20;

/// Samples per second of the decoded PCM.
const SAMPLE_RATE: f64 = 16_000.0;

fn start_error(error: StartError) -> DecodeError {
    match error {
        StartError::Input(super::input::InputError::Source(e)) => DecodeError::Source(e),
        StartError::Input(super::input::InputError::TooLarge) => {
            DecodeError::Spool(SpoolError::TooLarge)
        }
        StartError::Input(super::input::InputError::Io(e)) => DecodeError::Spool(SpoolError::Io(e)),
        StartError::NoSlot => DecodeError::Child(FailureReason::Timeout),
        StartError::Spawn(_) => DecodeError::Child(FailureReason::Exit),
    }
}

fn check_size(source: &dyn MediaSource) -> Result<(), DecodeError> {
    match source.len() {
        Some(0) => Err(DecodeError::EmptyInput),
        _ => Ok(()),
    }
}

/// Reads the container header: format, tags, duration and every stream (ffprobe's role in
/// v0.7.0), by `ffprobe -of json` in the sandboxed child.
///
/// The child reads a pipe, so a container whose length only its size tells (WAV, MP3) answers
/// without a duration; then, when the source fits the input spool, the child runs again over a
/// seekable copy.
///
/// # Errors
/// [`DecodeError`]: `Corrupt` when ffprobe cannot open the input at all.
pub async fn probe(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    limits: Limits,
) -> Result<MediaInfo, DecodeError> {
    check_size(&*source)?;
    let piped = probe_once(runner, Arc::clone(&source), limits, false).await?;
    let fits = source
        .len()
        .is_some_and(|n| n <= runner.settings().input_spool_max_bytes);
    if piped.duration_s.is_some() || !fits {
        return Ok(piped);
    }
    // The copy only adds the duration; a refusal to make one leaves the pipe's answer.
    Ok(probe_once(runner, source, limits, true)
        .await
        .unwrap_or(piped))
}

async fn probe_once(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    limits: Limits,
    seekable: bool,
) -> Result<MediaInfo, DecodeError> {
    let recipe = Recipe::probe_json();
    let started = if seekable {
        runner.start_seekable(&recipe, source, limits).await
    } else {
        runner.start(&recipe, source, limits).await
    };
    read_probe(started.map_err(start_error)?).await
}

/// [`probe`] of a local file read in place ([`Runner::start_file`]), as the playback cache keeps
/// its sources: a file is seekable, so one run answers the duration too.
///
/// # Errors
/// [`DecodeError`]: `Corrupt` when ffprobe cannot open the input at all.
pub async fn probe_file(
    runner: &Runner,
    path: &Path,
    limits: Limits,
) -> Result<MediaInfo, DecodeError> {
    let running = runner
        .start_file(&Recipe::probe_json(), path, limits)
        .await
        .map_err(start_error)?;
    read_probe(running).await
}

/// The JSON a probe child printed, once it ended.
async fn read_probe(mut running: Running) -> Result<MediaInfo, DecodeError> {
    let mut json = Vec::new();
    let read = (&mut running.stdout)
        .take(MAX_PROBE_BYTES as u64 + 1)
        .read_to_end(&mut json)
        .await;
    let finished = running.finish().await;
    if finished.ended != Ended::Exited {
        return Err(classify(&finished, 0));
    }
    if read.is_err() || json.len() > MAX_PROBE_BYTES {
        return Err(DecodeError::Child(FailureReason::Protocol));
    }
    if !finished.succeeded() {
        // ffprobe could not open it: classify the log (corrupt, unsupported, DRM).
        return Err(match classify(&finished, 0) {
            DecodeError::Child(FailureReason::Exit) => DecodeError::Corrupt,
            other => other,
        });
    }
    parse(&json).map_err(|_| DecodeError::Corrupt)
}

/// Runs one thumbnail pass; `Ok(None)` when the child wrote no frame.
async fn thumbnail_pass(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    spec: &ThumbnailSpec,
    skip_black: bool,
    limits: Limits,
) -> Result<Option<Vec<u8>>, DecodeError> {
    let mut running = runner
        .start(&Recipe::thumbnail(spec, skip_black), source, limits)
        .await
        .map_err(start_error)?;
    let mut image = Vec::new();
    let read = (&mut running.stdout)
        .take(MAX_THUMBNAIL_BYTES as u64 + 1)
        .read_to_end(&mut image)
        .await;
    let finished = running.finish().await;
    let header = finished.log.partial_header();
    let no_video = finished.ended == Ended::Exited
        && !header.container.is_empty()
        && !header.streams.iter().any(|s| s.kind == StreamKind::Video);
    if no_video {
        return Ok(None); // audio-only media has no frame to show
    }
    if read.is_err() || !finished.succeeded() {
        return Err(classify(&finished, 0));
    }
    if image.len() > MAX_THUMBNAIL_BYTES {
        return Err(DecodeError::Child(FailureReason::Protocol));
    }
    Ok((!image.is_empty()).then_some(image))
}

/// One WebP thumbnail: first with black frames dropped, then, if every sampled frame was black,
/// without (v0.7.0's fallback). `Ok(None)` when the media has no frame to show.
///
/// # Errors
/// [`DecodeError`] classified from the child's log.
pub async fn thumbnail(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    spec: &ThumbnailSpec,
    limits: Limits,
) -> Result<Option<Vec<u8>>, DecodeError> {
    check_size(&*source)?;
    if let Some(image) = thumbnail_pass(runner, Arc::clone(&source), spec, true, limits).await? {
        return Ok(Some(image));
    }
    thumbnail_pass(runner, source, spec, false, limits).await
}

/// An AAC/M4A rendition in a file under the runner's output directory; the caller persists or
/// uploads it, and dropping the path removes it.
///
/// # Errors
/// [`DecodeError`] classified from the child's log; `ZeroDuration` when nothing was written.
pub async fn render(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    spec: &RenditionSpec,
    limits: Limits,
) -> Result<tempfile::TempPath, DecodeError> {
    to_file(
        runner,
        source,
        &Recipe::rendition(spec),
        spec.audio_stream,
        limits,
    )
    .await
}

/// Audio stream `audio_stream` as a 16 kHz mono s16 WAV file under the runner's output
/// directory (the recording the diarization and cloud providers read).
///
/// # Errors
/// [`DecodeError`] as [`render`]: `NoAudioStream` and `TrackOutOfRange` name a missing track.
pub async fn wav(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    audio_stream: u32,
    max_bytes: u64,
    limits: Limits,
) -> Result<tempfile::TempPath, DecodeError> {
    to_file(
        runner,
        source,
        &Recipe::wav_16k_mono(audio_stream, max_bytes),
        audio_stream,
        limits,
    )
    .await
}

/// Runs a recipe whose output is one file in the runner's output directory.
///
/// # Errors
/// [`DecodeError`] classified from the child's log (`audio_stream` names the track a missing
/// stream is reported for); `ZeroDuration` when nothing was written.
pub(crate) async fn to_file(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    recipe: &Recipe,
    audio_stream: u32,
    limits: Limits,
) -> Result<tempfile::TempPath, DecodeError> {
    check_size(&*source)?;
    let running = runner
        .start(recipe, source, limits)
        .await
        .map_err(start_error)?;
    finish_file(running, audio_stream).await
}

async fn finish_file(
    mut running: Running,
    audio_stream: u32,
) -> Result<tempfile::TempPath, DecodeError> {
    let output = running.output_file.take();
    let finished = running.finish().await;
    if !finished.succeeded() {
        return Err(classify(&finished, audio_stream));
    }
    let output = output.ok_or(DecodeError::Child(FailureReason::Protocol))?;
    let written = std::fs::metadata(&output).map(|m| m.len()).unwrap_or(0);
    if written == 0 {
        return Err(DecodeError::ZeroDuration);
    }
    Ok(output)
}

/// Whether stream-copying joins the parts: every part has the first one's video codec and size
/// and audio codec and rate.
pub fn can_copy(parts: &[MediaInfo]) -> bool {
    parts.first().is_some_and(|first| {
        parts
            .iter()
            .all(|p| p.stitch_signature() == first.stitch_signature())
    })
}

/// The parts, in order, joined into one file under the runner's output directory.
///
/// # Errors
/// [`DecodeError`] as [`render`].
pub async fn stitch(
    runner: &Runner,
    parts: &[PathBuf],
    spec: &StitchSpec,
    limits: Limits,
) -> Result<tempfile::TempPath, DecodeError> {
    let running = runner
        .start_concat(&Recipe::stitch(spec), parts, limits)
        .await
        .map_err(start_error)?;
    finish_file(running, 0).await
}

/// What an audio export is asked to write.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ExportFormat {
    /// MP3.
    Mp3,
    /// 16-bit PCM WAV.
    Wav,
    /// Lossless FLAC.
    Flac,
    /// The source's codec copied into a matching container; MP3 for a codec without one.
    Original,
}

/// What an audio export is asked for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ExportRequest {
    /// The format of the file.
    pub format: ExportFormat,
    /// Audio track (`0:a:N`).
    pub audio_stream: u32,
    /// Largest output, bytes.
    pub max_bytes: u64,
}

/// An audio export: the file, and the name and type the engine chose for it.
#[derive(Debug)]
pub struct AudioExport {
    /// The file under the runner's output directory; dropping it removes it.
    pub path: tempfile::TempPath,
    /// Its extension, without the dot.
    pub extension: &'static str,
    /// Its MIME type.
    pub content_type: &'static str,
}

/// Source audio codec to the extension and MIME type of the container it is copied into
/// (v0.7.0's `_AUDIO_COPY_CONTAINERS`).
const COPY_CONTAINERS: &[(&str, &str, &str)] = &[
    ("aac", "m4a", "audio/mp4"),
    ("alac", "m4a", "audio/mp4"),
    ("mp3", "mp3", "audio/mpeg"),
    ("opus", "opus", "audio/opus"),
    ("vorbis", "ogg", "audio/ogg"),
    ("flac", "flac", "audio/flac"),
    ("ac3", "ac3", "audio/ac3"),
    ("eac3", "eac3", "audio/eac3"),
    ("pcm_s16le", "wav", "audio/wav"),
    ("pcm_s24le", "wav", "audio/wav"),
];

fn content_type_of(extension: &str) -> &'static str {
    match extension {
        "mp3" => "audio/mpeg",
        "wav" => "audio/wav",
        "flac" => "audio/flac",
        other => COPY_CONTAINERS
            .iter()
            .find(|(_, ext, _)| *ext == other)
            .map_or("audio/mpeg", |(_, _, content_type)| content_type),
    }
}

/// Audio stream `audio_stream` as an audio-only file in `format`.
///
/// For [`ExportFormat::Original`] the first step is a probe: the source codec picks the
/// container, and a source with no such audio stream is `NoAudioStream` before any encode starts.
///
/// # Errors
/// [`DecodeError`] as [`render`]: `NoAudioStream` and `TrackOutOfRange` name a missing track.
pub async fn audio_export(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    request: ExportRequest,
    limits: Limits,
) -> Result<AudioExport, DecodeError> {
    let ExportRequest {
        format,
        audio_stream,
        max_bytes,
    } = request;
    let codec = match format {
        ExportFormat::Mp3 => ExportCodec::Mp3,
        ExportFormat::Wav => ExportCodec::Wav,
        ExportFormat::Flac => ExportCodec::Flac,
        ExportFormat::Original => {
            let info = probe(runner, Arc::clone(&source), limits).await?;
            let audio = info.audio(audio_stream).ok_or(if info.audio(0).is_none() {
                DecodeError::NoAudioStream
            } else {
                DecodeError::TrackOutOfRange {
                    requested: audio_stream,
                }
            })?;
            COPY_CONTAINERS
                .iter()
                .find(|(name, _, _)| *name == audio.codec)
                .map_or(ExportCodec::Mp3, |(_, extension, _)| {
                    ExportCodec::Copy(extension)
                })
        }
    };
    let spec = AudioExportSpec {
        audio_stream,
        codec,
        max_bytes,
    };
    let path = to_file(
        runner,
        source,
        &Recipe::audio_export(&spec),
        audio_stream,
        limits,
    )
    .await?;
    let extension = codec.extension();
    Ok(AudioExport {
        path,
        extension,
        content_type: content_type_of(extension),
    })
}

/// `source`'s video and audio streams with the SRT text `subtitles` muxed in as a subtitle
/// track, in a file under the runner's output directory.
///
/// # Errors
/// [`DecodeError`] as [`render`]; a source with no video or no audio stream fails as the
/// child's log says.
pub async fn subtitle_mux(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    subtitles: &[u8],
    spec: &SubtitleMuxSpec,
    limits: Limits,
) -> Result<tempfile::TempPath, DecodeError> {
    check_size(&*source)?;
    let running = runner
        .start_subtitle_mux(spec, source, subtitles, limits)
        .await
        .map_err(start_error)?;
    finish_file(running, 0).await
}

/// Decodes one span of one audio stream to 16 kHz mono f32 samples (`s16 / 32768.0`, the
/// whole-file spool's conversion), in memory: the span is seconds, not a recording.
///
/// The child never produces more than the span plus a second of slack; more is a protocol
/// failure, so the read is bounded by the request and not by the file.
///
/// # Errors
/// [`DecodeError`] classified from the child's log; `ZeroDuration` when the span starts at or
/// after the end of the stream.
pub async fn decode_span(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    span: &SpanSpec,
    limits: Limits,
) -> Result<Vec<f32>, DecodeError> {
    check_size(&*source)?;
    let mut running = runner
        .start(&Recipe::audio_span(span), source, limits)
        .await
        .map_err(start_error)?;
    #[expect(
        clippy::cast_possible_truncation,
        clippy::cast_sign_loss,
        reason = "a span's sample count is far below u64"
    )]
    let max_bytes =
        ((span.duration_s.max(0.0) * SAMPLE_RATE).ceil() as u64 + SAMPLE_RATE as u64) * 2;
    let mut bytes = Vec::new();
    let read = (&mut running.stdout)
        .take(max_bytes + 1)
        .read_to_end(&mut bytes)
        .await;
    let finished = running.finish().await;
    if read.is_err() || !finished.succeeded() {
        return Err(classify(&finished, span.audio_stream));
    }
    if bytes.len() as u64 > max_bytes || bytes.len() % 2 != 0 {
        return Err(DecodeError::Child(FailureReason::Protocol));
    }
    if bytes.is_empty() {
        return Err(DecodeError::ZeroDuration);
    }
    Ok(bytes
        .chunks_exact(2)
        .map(|b| f32::from(i16::from_le_bytes([b[0], b[1]])) / 32768.0)
        .collect())
}
