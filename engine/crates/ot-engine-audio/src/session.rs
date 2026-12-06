//! The parent's side of one decode: serve the child's reads, validate what it sends, hand the
//! blocks on, and end the child cleanly.
//!
//! The child is treated as hostile: a `Read` is bounded by the configured chunk and the object
//! size, a `Pcm` frame must carry the next index and at most one second, the running total is
//! capped, and a frame that breaks any rule ends the job with a protocol failure. A crash, a
//! limit or a filter kill fails only this session.

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use futures_util::{SinkExt as _, StreamExt as _};
use tokio::net::UnixStream;
use tokio::process::Child;
use tokio::sync::{OwnedSemaphorePermit, Semaphore, mpsc, oneshot};
use tokio::time::Instant;
use tokio_util::codec::{Framed, LengthDelimitedCodec};

use crate::child::{ChildCommand, OsSupervisor, Spawned, Supervisor, reap, spawn_child};
use crate::decoder::{
    BLOCK_CHANNEL_CAPACITY, DecodeRequest, DecodeSession, Decoder, PcmBlock, StreamProbe,
};
use crate::errors::DecodeError;
use crate::metrics::{DecodeMetrics, FailureReason, NoMetrics};
use crate::protocol::{ChildFailure, ChildFrame, ParentFrame, Start, codec};
use crate::range_cache::RangeCache;
use crate::source::{FetchError, MediaSource};

/// Settings of the child decoder that are not per request.
#[derive(Debug, Clone, Copy)]
pub struct ChildSettings {
    /// Size of the read-ahead window (`decode.read_ahead_mib`).
    pub read_ahead_bytes: usize,
    /// Size of one read (`decode.read_chunk_mib`).
    pub read_chunk_bytes: usize,
    /// Wait before SIGTERM and after it when ending a child.
    pub reap_grace: Duration,
    /// Time the child has to produce its first block (`decode.first_audio_timeout_s`).
    pub first_audio_timeout: Duration,
    /// Children alive at once (`decode.concurrency`). A slot is held until the child process is
    /// really gone, not until the parent gave up waiting for it.
    pub max_concurrent: usize,
    /// Refuse a child that has not sandboxed itself: before its first frame is answered the
    /// parent reads `/proc/<pid>/status` and wants `Seccomp: 2` and `NoNewPrivs: 1`. Always on
    /// in the engine; only tests with a child that does not sandbox turn it off.
    pub require_sandbox: bool,
}

/// Decodes in a child process speaking [`crate::protocol`].
pub struct ChildDecoder {
    command: ChildCommand,
    settings: ChildSettings,
    supervisor: Arc<dyn Supervisor>,
    metrics: Arc<dyn DecodeMetrics>,
    slots: Arc<Semaphore>,
    unreaped: Arc<AtomicUsize>,
}

impl ChildDecoder {
    /// A decoder that signals through the kernel and discards metrics.
    pub fn new(command: ChildCommand, settings: ChildSettings) -> Self {
        Self::with(
            command,
            settings,
            Arc::new(OsSupervisor),
            Arc::new(NoMetrics),
        )
    }

    /// A decoder with explicit supervision and metrics.
    pub fn with(
        command: ChildCommand,
        settings: ChildSettings,
        supervisor: Arc<dyn Supervisor>,
        metrics: Arc<dyn DecodeMetrics>,
    ) -> Self {
        Self {
            slots: Arc::new(Semaphore::new(settings.max_concurrent.max(1))),
            unreaped: Arc::new(AtomicUsize::new(0)),
            command,
            settings,
            supervisor,
            metrics,
        }
    }

    /// Children that outlived their session and are still running (they ignored SIGTERM). Their
    /// slots stay taken; a server that sees more than zero here should report itself degraded.
    pub fn unreaped_children(&self) -> usize {
        self.unreaped.load(Ordering::Relaxed)
    }
}

impl Decoder for ChildDecoder {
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
        let cache = RangeCache::new(
            source,
            self.settings.read_ahead_bytes,
            self.settings.read_chunk_bytes,
        )?;
        let (probe_tx, probe) = oneshot::channel();
        let (blocks_tx, blocks) = mpsc::channel(BLOCK_CHANNEL_CAPACITY);
        let run = Run {
            req,
            cache,
            size,
            settings: self.settings,
            supervisor: Arc::clone(&self.supervisor),
            metrics: Arc::clone(&self.metrics),
            probe_tx: Some(probe_tx),
            blocks_tx,
            unreaped: Arc::clone(&self.unreaped),
            child_pid: None,
        };
        let command = self.command.clone();
        let slots = Arc::clone(&self.slots);
        tokio::spawn(async move {
            let permit = match run.acquire_slot(slots).await {
                Ok(permit) => permit,
                Err(DecodeError::Cancelled) => return,
                Err(error) => return run.fail(error).await,
            };
            match spawn_child(&command).await {
                Ok(spawned) => run.drive(spawned, permit).await,
                Err(_) => run.fail(DecodeError::Child(FailureReason::Exit)).await,
            }
        });
        Ok(DecodeSession { probe, blocks })
    }
}

type Channel = Framed<UnixStream, LengthDelimitedCodec>;

struct Run {
    req: DecodeRequest,
    cache: RangeCache,
    size: u64,
    settings: ChildSettings,
    supervisor: Arc<dyn Supervisor>,
    metrics: Arc<dyn DecodeMetrics>,
    probe_tx: Option<oneshot::Sender<Result<StreamProbe, DecodeError>>>,
    blocks_tx: mpsc::Sender<Result<PcmBlock, DecodeError>>,
    unreaped: Arc<AtomicUsize>,
    child_pid: Option<u32>,
}

/// Counters of one conversation.
#[derive(Default)]
struct Tally {
    next_index: u64,
    samples: u64,
    source_error: Option<FetchError>,
    sandbox_checked: bool,
}

impl Run {
    /// Waits for a decode slot, for no longer than the wall clock and not past a dropped session.
    async fn acquire_slot(
        &self,
        slots: Arc<Semaphore>,
    ) -> Result<OwnedSemaphorePermit, DecodeError> {
        let deadline = Instant::now() + self.req.limits.wall_clock;
        tokio::select! {
            biased;
            () = self.blocks_tx.closed() => Err(DecodeError::Cancelled),
            got = tokio::time::timeout_at(deadline, slots.acquire_owned()) => match got {
                Ok(Ok(permit)) => Ok(permit),
                _ => Err(DecodeError::Child(FailureReason::Timeout)),
            },
        }
    }

    /// A child that ignored SIGTERM is still running. Its slot (and so its share of CPU and
    /// memory) stays taken until the kernel ends it; nothing here ever sends SIGKILL.
    fn keep_until_gone(&self, mut child: Child, permit: OwnedSemaphorePermit) {
        self.unreaped.fetch_add(1, Ordering::Relaxed);
        self.metrics.unreaped_children(1);
        let (unreaped, metrics) = (Arc::clone(&self.unreaped), Arc::clone(&self.metrics));
        tokio::spawn(async move {
            // Unbounded on purpose: this only watches a process that nothing else can end.
            let _ = child.wait().await;
            unreaped.fetch_sub(1, Ordering::Relaxed);
            metrics.unreaped_children(-1);
            drop(permit);
        });
    }

    async fn drive(mut self, spawned: Spawned, permit: OwnedSemaphorePermit) {
        let Spawned { channel, mut child } = spawned;
        self.child_pid = child.id();
        let mut framed = Framed::new(channel, codec(self.cache.max_read()));
        let mut tally = Tally::default();
        let started = Instant::now();
        let wall_deadline = started + self.req.limits.wall_clock;
        // The wall clock and a dropped session end the conversation wherever it is waiting,
        // including a write to a child that has stopped reading, which no inner `select!` sees.
        let watcher = self.blocks_tx.clone();
        let result = tokio::select! {
            biased;
            () = watcher.closed() => Err(DecodeError::Cancelled),
            ended = tokio::time::timeout_at(wall_deadline, self.converse(&mut framed, &mut tally, started)) => {
                ended.unwrap_or(Err(DecodeError::Child(FailureReason::Timeout)))
            }
        };
        // Closing the channel is how a child is told to stop.
        drop(framed);
        let reaped = reap(&mut child, self.settings.reap_grace, &*self.supervisor).await;
        self.supervisor.reaped(&reaped);
        if reaped.exit.is_none() {
            self.keep_until_gone(child, permit);
        } else {
            drop(permit);
        }
        let Err(error) = result else { return };
        let error = match error {
            DecodeError::Child(FailureReason::Exit) => {
                match (tally.source_error.take(), reaped.exit) {
                    (Some(fetch), _) => DecodeError::Source(fetch),
                    (None, Some(exit)) => DecodeError::Child(exit.failure_reason()),
                    (None, None) => DecodeError::Child(FailureReason::Exit),
                }
            }
            other => other,
        };
        self.fail(error).await;
    }

    /// Reports a failure, counted once. A failure before the probe arrived is the probe's, and it
    /// also ends the block stream: a consumer that reads only the blocks must see the error, never
    /// a clean end without audio (wave 6: a child that refused to run ended a session with 0
    /// samples and no error). Before the probe no block can be queued (a `Pcm` frame before it is
    /// a protocol failure), so that send finds room and does not wait.
    async fn fail(mut self, error: DecodeError) {
        if let DecodeError::Child(reason) = &error {
            self.metrics.failure(*reason);
        }
        if let Some(probe_tx) = self.probe_tx.take() {
            let _ = probe_tx.send(Err(error.duplicate()));
        }
        let _ = self.blocks_tx.send(Err(error)).await;
    }

    async fn converse(
        &mut self,
        framed: &mut Channel,
        tally: &mut Tally,
        started: Instant,
    ) -> Result<(), DecodeError> {
        let first_deadline = started + self.settings.first_audio_timeout;
        let start = Start {
            audio_stream_index: self.req.audio_stream_index,
            object_size: self.size,
            max_samples: self.req.limits.max_samples,
            cpu_seconds: self.req.limits.cpu_seconds,
            address_space_mib: self.req.limits.address_space_mib,
            max_read: u32::try_from(self.cache.max_read()).unwrap_or(u32::MAX),
        };
        send(framed, ParentFrame::Start(start)).await?;
        loop {
            let item = if tally.next_index == 0 {
                // No block yet: the first-audio timeout applies on top of the wall clock.
                tokio::time::timeout_at(first_deadline, framed.next())
                    .await
                    .map_err(|_| DecodeError::Child(FailureReason::Timeout))?
            } else {
                framed.next().await
            };
            let body = match item {
                None => return Err(DecodeError::Child(FailureReason::Exit)),
                Some(Err(_)) => return Err(DecodeError::Child(FailureReason::Protocol)),
                Some(Ok(body)) => body,
            };
            let frame = ChildFrame::decode(&body)
                .map_err(|_| DecodeError::Child(FailureReason::Protocol))?;
            if self.settings.require_sandbox && !tally.sandbox_checked {
                self.confirm_sandbox().await?;
                tally.sandbox_checked = true;
            }
            if self.handle(frame, framed, tally).await? {
                return Ok(());
            }
        }
    }

    /// The child must have sandboxed itself before it sent its first frame.
    async fn confirm_sandbox(&self) -> Result<(), DecodeError> {
        let refused = || DecodeError::Child(FailureReason::Protocol);
        let pid = self.child_pid.ok_or_else(refused)?;
        let status = tokio::fs::read_to_string(format!("/proc/{pid}/status"))
            .await
            .map_err(|_| refused())?;
        if crate::sandbox::status_confirms_sandbox(&status) {
            Ok(())
        } else {
            Err(refused())
        }
    }

    /// Handles one frame; `true` when the stream is complete.
    async fn handle(
        &mut self,
        frame: ChildFrame,
        framed: &mut Channel,
        tally: &mut Tally,
    ) -> Result<bool, DecodeError> {
        let protocol = || DecodeError::Child(FailureReason::Protocol);
        match frame {
            ChildFrame::Read { offset, len } => {
                if len == 0 || len as usize > self.cache.max_read() {
                    return Err(protocol());
                }
                let reply = match self.cache.read_at(offset, len).await {
                    Ok(bytes) => ParentFrame::Data(bytes),
                    Err(error) => {
                        tally.source_error = Some(error);
                        ParentFrame::ReadFailed
                    }
                };
                send(framed, reply).await?;
            }
            ChildFrame::Probe(probe) => {
                let tx = self.probe_tx.take().ok_or_else(protocol)?;
                if probe.selected >= probe.audio_streams {
                    return Err(protocol());
                }
                if tx.send(Ok(probe)).is_err() {
                    return Err(DecodeError::Cancelled);
                }
            }
            ChildFrame::Pcm { index, samples } => {
                if self.probe_tx.is_some() || index != tally.next_index || samples.is_empty() {
                    return Err(protocol());
                }
                tally.samples += samples.len() as u64;
                if tally.samples > self.req.limits.max_samples {
                    return Err(DecodeError::TooLong);
                }
                tally.next_index += 1;
                let block = PcmBlock { index, samples };
                if self.blocks_tx.send(Ok(block)).await.is_err() {
                    return Err(DecodeError::Cancelled);
                }
            }
            ChildFrame::Done { total_samples } => {
                if self.probe_tx.is_some() || total_samples != tally.samples {
                    return Err(protocol());
                }
                if tally.samples == 0 {
                    return Err(DecodeError::ZeroDuration);
                }
                return Ok(true);
            }
            ChildFrame::Failed(kind) => return Err(self.media_error(kind, tally)),
        }
        Ok(false)
    }

    fn media_error(&self, kind: ChildFailure, tally: &mut Tally) -> DecodeError {
        if let Some(fetch) = tally.source_error.take() {
            // The child failed because we could not give it bytes: the source is the cause.
            return DecodeError::Source(fetch);
        }
        match kind {
            ChildFailure::NoAudioStream => DecodeError::NoAudioStream,
            ChildFailure::TrackOutOfRange => DecodeError::TrackOutOfRange {
                requested: self.req.audio_stream_index,
            },
            ChildFailure::Corrupt => DecodeError::Corrupt,
            ChildFailure::Unsupported => DecodeError::Unsupported,
            ChildFailure::Drm => DecodeError::Drm,
            ChildFailure::OutOfMemory => DecodeError::Child(FailureReason::MemoryLimit),
            ChildFailure::Internal => DecodeError::Child(FailureReason::Exit),
        }
    }
}

async fn send(framed: &mut Channel, frame: ParentFrame) -> Result<(), DecodeError> {
    framed
        .send(frame.encode())
        .await
        .map_err(|_| DecodeError::Child(FailureReason::Exit))
}
