//! Media operations on the runner besides a whole-recording decode: probe, thumbnail, playback
//! rendition, and the decode of one span.
//!
//! Each is one recipe run in the sandboxed child, with its failure classified the way the decode
//! classifies (`decode::classify`), so a user sees the same sentence whichever operation met the
//! broken file.

use std::path::Path;
use std::sync::Arc;

use tokio::io::AsyncReadExt as _;

use super::args::{Recipe, RenditionSpec, SpanSpec, ThumbnailSpec};
use super::decode::classify;
use super::log::{Header, StreamKind};
use super::runner::{Ended, Limits, Runner, Running, StartError};
use crate::errors::DecodeError;
use crate::metrics::FailureReason;
use crate::source::MediaSource;
use crate::spool::SpoolError;

/// Largest thumbnail read from the child, bytes.
pub const MAX_THUMBNAIL_BYTES: usize = 8 << 20;

/// Samples per second of the decoded PCM.
const SAMPLE_RATE: f64 = 16_000.0;

/// What a probe found.
#[derive(Debug, Clone, PartialEq)]
pub struct MediaInfo {
    /// The demuxer names (`mov,mp4,m4a,3gp,3g2,mj2`), ffprobe's `format_name`.
    pub format_name: String,
    /// The ISO-BMFF major brand, when the container declares one.
    pub major_brand: Option<String>,
    /// Declared duration, seconds.
    pub duration_s: Option<f64>,
    /// The streams in order.
    pub streams: Vec<super::log::InputStream>,
}

impl MediaInfo {
    /// The `n`th audio stream.
    pub fn audio(&self, n: u32) -> Option<&super::log::InputStream> {
        self.streams
            .iter()
            .filter(|s| s.kind == StreamKind::Audio)
            .nth(n as usize)
    }
}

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

/// Reads the container header: format, brand, duration and streams (ffprobe's role in v0.7.0).
///
/// # Errors
/// [`DecodeError`]: `Corrupt` when ffmpeg cannot open the input at all.
pub async fn probe(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    limits: Limits,
) -> Result<MediaInfo, DecodeError> {
    check_size(&*source)?;
    let running = runner
        .start(&Recipe::probe(), source, limits)
        .await
        .map_err(start_error)?;
    probed(running).await
}

/// [`probe`] of a local file read in place ([`Runner::start_file`]).
///
/// # Errors
/// [`DecodeError`]: `Corrupt` when ffmpeg cannot open the input at all.
pub async fn probe_file(
    runner: &Runner,
    path: &Path,
    limits: Limits,
) -> Result<MediaInfo, DecodeError> {
    let running = runner
        .start_file(&Recipe::probe(), path, limits)
        .await
        .map_err(start_error)?;
    probed(running).await
}

/// The header a finished probe child printed.
async fn probed(running: Running) -> Result<MediaInfo, DecodeError> {
    let finished = running.finish().await;
    if finished.ended != Ended::Exited {
        return Err(classify(&finished, 0));
    }
    let header: &Header = finished.log.partial_header();
    if header.container.is_empty() {
        // ffmpeg could not open it: classify the log (corrupt, unsupported, DRM).
        return Err(match classify(&finished, 0) {
            DecodeError::Child(FailureReason::Exit) => DecodeError::Corrupt,
            other => other,
        });
    }
    Ok(MediaInfo {
        format_name: header.container.clone(),
        major_brand: header.major_brand.clone(),
        duration_s: header.duration_s,
        streams: header.streams.clone(),
    })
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
    encode_to_file(
        runner,
        source,
        Recipe::rendition(spec),
        spec.audio_stream,
        limits,
    )
    .await
}

/// Runs a recipe whose output is one file in the runner's output directory.
///
/// # Errors
/// [`DecodeError`] classified from the child's log (`audio_stream` names the track a missing
/// stream is reported for); `ZeroDuration` when nothing was written.
pub(crate) async fn encode_to_file(
    runner: &Runner,
    source: Arc<dyn MediaSource>,
    recipe: Recipe,
    audio_stream: u32,
    limits: Limits,
) -> Result<tempfile::TempPath, DecodeError> {
    check_size(&*source)?;
    let mut running = runner
        .start(&recipe, source, limits)
        .await
        .map_err(start_error)?;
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
