//! Media operations on the runner besides decoding: probe, thumbnail, playback rendition.
//!
//! Each is one recipe run in the sandboxed child, with its failure classified the way the decode
//! classifies (`decode::classify`), so a user sees the same sentence whichever operation met the
//! broken file.

use std::path::PathBuf;
use std::sync::Arc;

use tokio::io::AsyncReadExt as _;

use super::args::{Recipe, RenditionSpec, StitchSpec, ThumbnailSpec};
use super::decode::classify;
use super::ffprobe::parse;
pub use super::ffprobe::{MediaInfo, StreamInfo};
use super::log::StreamKind;
use super::runner::{Ended, Limits, Runner, StartError};
use crate::errors::DecodeError;
use crate::metrics::FailureReason;
use crate::source::MediaSource;
use crate::spool::SpoolError;

/// Largest thumbnail read from the child, bytes.
pub const MAX_THUMBNAIL_BYTES: usize = 8 << 20;

/// Largest ffprobe output read from the child, bytes.
pub const MAX_PROBE_BYTES: usize = 4 << 20;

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
    let mut running = started.map_err(start_error)?;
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

async fn to_file(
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
    mut running: super::runner::Running,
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
