//! The audio decoder on the ffmpeg runner: one audio stream to 16 kHz mono s16 blocks.
//!
//! The child's stdout is cut into one-second [`PcmBlock`]s, the probe is built from the log
//! header (container, audio streams, duration, and the decoders the child opened: exactly one,
//! the selected audio stream's), and a failure is classified from the log the way the v0.7.0
//! Python path did (`audio_processor.extract_audio_from_video` / `convert_audio_format`), so a
//! user sees the same sentence ([`crate::errors::text`]).

use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::AudioSeconds;
use tokio::io::AsyncReadExt as _;
use tokio::sync::{mpsc, oneshot};

use super::args::Recipe;
use super::input::InputError;
use super::log::{Header, LogParser, StreamKind};
use super::runner::{Ended, Finished, Limits, Runner, Running, StartError};
use crate::decoder::{
    BLOCK_CHANNEL_CAPACITY, CodecKind, ContainerKind, DecodeRequest, DecodeSession, Decoder,
    MAX_BLOCK_SAMPLES, PcmBlock, StreamProbe,
};
use crate::errors::DecodeError;
use crate::metrics::{DecodeMetrics, FailureReason};
use crate::source::{FetchError, MediaSource};
use crate::spool::SpoolError;

/// How long the log header may trail the first PCM bytes (ffmpeg prints it before it writes
/// output, but stdout and stderr are separate pipes).
const HEADER_GRACE: Duration = Duration::from_secs(5);

/// Decodes through the sandboxed ffmpeg child.
pub struct FfmpegDecoder {
    runner: Arc<Runner>,
    first_audio_timeout: Duration,
    metrics: Arc<dyn DecodeMetrics>,
}

impl std::fmt::Debug for FfmpegDecoder {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("FfmpegDecoder")
            .field("runner", &self.runner)
            .field("first_audio_timeout", &self.first_audio_timeout)
            .finish_non_exhaustive()
    }
}

impl FfmpegDecoder {
    /// A decoder over `runner`; a child with no audio after `first_audio_timeout` is ended.
    pub fn new(
        runner: Arc<Runner>,
        first_audio_timeout: Duration,
        metrics: Arc<dyn DecodeMetrics>,
    ) -> Self {
        Self {
            runner,
            first_audio_timeout,
            metrics,
        }
    }
}

impl Decoder for FfmpegDecoder {
    fn start(
        &self,
        req: DecodeRequest,
        source: Arc<dyn MediaSource>,
    ) -> Result<DecodeSession, DecodeError> {
        let size = source
            .len()
            .ok_or_else(|| FetchError::Transport("the source has no known size".into()))?;
        if size == 0 {
            return Err(DecodeError::EmptyInput);
        }
        let (probe_tx, probe) = oneshot::channel();
        let (blocks_tx, blocks) = mpsc::channel(BLOCK_CHANNEL_CAPACITY);
        let mut run = Run {
            req,
            first_audio_timeout: self.first_audio_timeout,
            metrics: Arc::clone(&self.metrics),
            probe_tx: Some(probe_tx),
            blocks_tx,
        };
        let runner = Arc::clone(&self.runner);
        tokio::spawn(async move {
            let limits = Limits {
                cpu_seconds: run.req.limits.cpu_seconds,
                address_space_mib: run.req.limits.address_space_mib,
                wall_clock: run.req.limits.wall_clock,
                nice: 0,
            };
            let recipe = Recipe::audio_decode(run.req.audio_stream_index);
            let started = tokio::select! {
                biased;
                () = run.blocks_tx.closed() => return,
                started = runner.start(&recipe, source, limits) => started,
            };
            match started {
                Ok(running) => {
                    let outcome = run.drive(running).await;
                    if let Err(error) = outcome {
                        run.fail(error).await;
                    }
                }
                Err(StartError::Input(e)) => run.fail(input_error(e)).await,
                Err(StartError::NoSlot) => {
                    run.fail(DecodeError::Child(FailureReason::Timeout)).await
                }
                Err(StartError::Spawn(_)) => {
                    run.fail(DecodeError::Child(FailureReason::Exit)).await
                }
            }
        });
        Ok(DecodeSession { probe, blocks })
    }
}

struct Run {
    req: DecodeRequest,
    first_audio_timeout: Duration,
    metrics: Arc<dyn DecodeMetrics>,
    probe_tx: Option<oneshot::Sender<Result<StreamProbe, DecodeError>>>,
    blocks_tx: mpsc::Sender<Result<PcmBlock, DecodeError>>,
}

/// The decode failure of an input that could not be prepared.
fn input_error(error: InputError) -> DecodeError {
    match error {
        InputError::Source(e) => DecodeError::Source(e),
        InputError::TooLarge => DecodeError::Spool(SpoolError::TooLarge),
        InputError::Io(e) => DecodeError::Spool(SpoolError::Io(e)),
    }
}

/// Bytes of one full block.
const BLOCK_BYTES: usize = MAX_BLOCK_SAMPLES * 2;

impl Run {
    /// Reports a failure once: on the probe if it was not sent yet, and on the block stream.
    async fn fail(&mut self, error: DecodeError) {
        if let DecodeError::Child(reason) = &error {
            self.metrics.failure(*reason);
        }
        if let Some(probe_tx) = self.probe_tx.take() {
            let _ = probe_tx.send(Err(error.duplicate()));
        }
        let _ = self.blocks_tx.send(Err(error)).await;
    }

    /// Reads stdout to its end; `Ok` after a complete decode (the stream then ends with `None`).
    async fn drive(&mut self, mut running: Running) -> Result<(), DecodeError> {
        let mut block = Vec::with_capacity(BLOCK_BYTES);
        let mut buf = vec![0u8; BLOCK_BYTES];
        let mut index = 0u64;
        let mut samples = 0u64;
        let first_deadline = tokio::time::Instant::now() + self.first_audio_timeout;
        loop {
            let first = index == 0 && block.is_empty();
            let read = running.stdout.read(&mut buf);
            // No audio yet: the first-audio timeout applies on top of the wall clock.
            let bounded = async {
                if first {
                    tokio::time::timeout_at(first_deadline, read)
                        .await
                        .map_err(|_| DecodeError::Child(FailureReason::Timeout))
                } else {
                    Ok(read.await)
                }
            };
            let read = tokio::select! {
                biased;
                () = self.blocks_tx.closed() => return Err(DecodeError::Cancelled),
                read = bounded => read?,
            };
            let n = read.map_err(|_| DecodeError::Child(FailureReason::Exit))?;
            if n == 0 {
                break;
            }
            if self.probe_tx.is_some() {
                self.send_probe(&mut running).await?;
            }
            let mut rest = &buf[..n];
            while !rest.is_empty() {
                let take = (BLOCK_BYTES - block.len()).min(rest.len());
                block.extend_from_slice(&rest[..take]);
                rest = &rest[take..];
                if block.len() == BLOCK_BYTES {
                    samples += MAX_BLOCK_SAMPLES as u64;
                    self.emit(&mut block, &mut index, samples).await?;
                }
            }
        }
        let finished = running.finish().await;
        if !finished.succeeded() {
            return Err(classify(&finished, self.req.audio_stream_index));
        }
        if block.len() % 2 != 0 {
            return Err(DecodeError::Child(FailureReason::Protocol));
        }
        if !block.is_empty() {
            samples += (block.len() / 2) as u64;
            self.emit(&mut block, &mut index, samples).await?;
        }
        if samples == 0 {
            return Err(DecodeError::ZeroDuration);
        }
        Ok(())
    }

    async fn emit(
        &mut self,
        block: &mut Vec<u8>,
        index: &mut u64,
        total: u64,
    ) -> Result<(), DecodeError> {
        if total > self.req.limits.max_samples {
            return Err(DecodeError::TooLong);
        }
        let samples: Box<[i16]> = block
            .chunks_exact(2)
            .map(|b| i16::from_le_bytes([b[0], b[1]]))
            .collect();
        block.clear();
        let pcm = PcmBlock {
            index: *index,
            samples,
        };
        *index += 1;
        self.blocks_tx
            .send(Ok(pcm))
            .await
            .map_err(|_| DecodeError::Cancelled)
    }

    async fn send_probe(&mut self, running: &mut Running) -> Result<(), DecodeError> {
        let header = tokio::time::timeout(HEADER_GRACE, running.header())
            .await
            .ok()
            .flatten()
            .ok_or(DecodeError::Child(FailureReason::Protocol))?;
        let probe = probe_of(&header, self.req.audio_stream_index)
            .ok_or(DecodeError::Child(FailureReason::Protocol))?;
        if let Some(tx) = self.probe_tx.take()
            && tx.send(Ok(probe)).is_err()
        {
            return Err(DecodeError::Cancelled);
        }
        Ok(())
    }
}

/// The probe of a complete header; `None` when the header contradicts the request (no such
/// audio stream).
pub(crate) fn probe_of(header: &Header, selected: u32) -> Option<StreamProbe> {
    let audio_streams = header.audio_streams();
    if selected >= audio_streams {
        return None;
    }
    let opened_decoders = header
        .mapped
        .iter()
        .map(|m| match header.streams.get(m.input_stream) {
            Some(s) if s.kind == StreamKind::Audio => codec_kind(&m.decoder),
            _ => CodecKind::NotAudio,
        })
        .collect();
    Some(StreamProbe {
        container: container_kind(&header.container),
        audio_streams,
        selected,
        duration: header.duration_s.map(AudioSeconds),
        opened_decoders,
    })
}

fn container_kind(demuxers: &str) -> ContainerKind {
    match demuxers.split(',').next().unwrap_or_default() {
        "mov" => ContainerKind::Mp4,
        "matroska" => ContainerKind::Matroska,
        "ogg" => ContainerKind::Ogg,
        "mp3" => ContainerKind::Mp3,
        "flac" => ContainerKind::Flac,
        "wav" => ContainerKind::Wav,
        "aac" => ContainerKind::Aac,
        _ => ContainerKind::Other,
    }
}

fn codec_kind(decoder: &str) -> CodecKind {
    match decoder {
        "aac" | "aac_fixed" => CodecKind::Aac,
        "mp3" | "mp3float" => CodecKind::Mp3,
        "opus" | "libopus" => CodecKind::Opus,
        "vorbis" | "libvorbis" => CodecKind::Vorbis,
        "flac" => CodecKind::Flac,
        d if d.starts_with("pcm_") => CodecKind::Pcm,
        _ => CodecKind::OtherAudio,
    }
}

/// Whether the log reads like DRM, as `audio_processor._looks_drm_protected` decides.
fn looks_drm(log: &LogParser) -> bool {
    log.mentions_lowercase("encrypted")
        || log.mentions_lowercase("drm")
        || (log.mentions_lowercase("invalid argument") && log.mentions_lowercase("cenc"))
}

/// The failure of a run that did not succeed, in `audio_processor`'s order: no audio first
/// (a valid audio-less video fails on the output side, never with "Invalid data"), then corrupt,
/// unsupported, DRM.
pub(crate) fn classify(finished: &Finished, requested: u32) -> DecodeError {
    match finished.ended {
        Ended::Cancelled => return DecodeError::Cancelled,
        Ended::WallClock => return DecodeError::Child(FailureReason::Timeout),
        Ended::SandboxRefused => return DecodeError::Child(FailureReason::Protocol),
        Ended::Exited => {}
    }
    if let Some(error) = &finished.source_error {
        return DecodeError::Source(error.clone());
    }
    let log = &finished.log;
    match finished.exit {
        Some(crate::child::ExitKind::Code(_)) => {}
        Some(other) => return DecodeError::Child(other.failure_reason()),
        None => return DecodeError::Child(FailureReason::Exit),
    }
    if log.mentions("does not contain any stream")
        || log.mentions("matches no streams")
        || log.mentions("No audio streams found")
        || log.mentions("does not contain audio")
    {
        return if log.partial_header().audio_streams() == 0 {
            DecodeError::NoAudioStream
        } else {
            DecodeError::TrackOutOfRange { requested }
        };
    }
    if log.mentions("Invalid data found when processing input")
        || log.mentions("moov atom not found")
    {
        return DecodeError::Corrupt;
    }
    if log.mentions("Unknown format") || log.mentions("not supported") {
        return DecodeError::Unsupported;
    }
    if looks_drm(log) {
        return DecodeError::Drm;
    }
    if log.mentions("Cannot allocate memory") {
        return DecodeError::Child(FailureReason::MemoryLimit);
    }
    DecodeError::Child(FailureReason::Exit)
}
