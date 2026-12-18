//! The runner's live units: one tick of live diarization, the segmentation of every
//! session's window or the masked embeddings of their local speakers, as one backend call. The
//! caller has already batched every session into the unit, so it never waits for company.

use std::sync::Arc;
use std::time::{Duration, Instant};

use ot_engine_core::metrics::{ModelOp, ModelOutcome, ModelPhase};
use ot_engine_core::transfer::{HostMemory, Transfer, TransferKind};
use ot_engine_core::{AudioSeconds, JobCtx, StageName};
use tokio::sync::oneshot;

use super::{Common, Kind, Loop, QueuedGuard, RunnerHandle, SAMPLE_RATE, Work, guarded};
use crate::backend::DiarBackend;
use crate::error::DiarError;
use crate::live::{LocalActivity, MaskedItem};
use crate::types::Vector;

/// How long after a segmentation unit the runner waits for the same tick's embedding call: it
/// is made the moment the segmentation is answered, so this only covers the caller's wake-up.
const FOLLOW_UP: Duration = Duration::from_millis(25);

/// How long after its last live unit the live diarizer counts as active: longer than any batch
/// unit a tick waits behind, so a tick that waited out a long file still finds its reserve.
const ACTIVE_FOR: Duration = Duration::from_secs(30);

/// When the runner holds batch work back for live diarization (module docs of the runner, "Live
/// before batch"). Every hold is bounded, so batch keeps at least its units between them.
#[derive(Debug)]
pub(super) struct LiveHold {
    reserve: Duration,
    last_live: Option<Instant>,
    last: Last,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Last {
    Segment,
    Embed,
    Batch,
}

impl LiveHold {
    pub(super) fn new(reserve: Duration) -> Self {
        Self {
            reserve,
            last_live: None,
            last: Last::Batch,
        }
    }

    /// How long to wait for a live unit before taking batch work, if at all: after a tick's
    /// segmentation, its embedding call; after a batch unit while live sessions are diarized,
    /// the next tick (due within the reserve).
    pub(super) fn wait(&self, now: Instant) -> Option<Duration> {
        let active = self
            .last_live
            .is_some_and(|t| now.saturating_duration_since(t) <= ACTIVE_FOR);
        match self.last {
            Last::Segment => Some(FOLLOW_UP),
            Last::Batch if active && !self.reserve.is_zero() => Some(self.reserve),
            Last::Batch | Last::Embed => None,
        }
    }

    /// Records the unit the runner takes now.
    pub(super) fn took(&mut self, work: &Work, now: Instant) {
        self.last = match work {
            Work::Live(LiveWork {
                op: LiveOp::Segment(_),
                ..
            }) => Last::Segment,
            Work::Live(_) => Last::Embed,
            Work::Diar(_) | Work::Embed(_) => Last::Batch,
        };
        if matches!(work, Work::Live(_)) {
            self.last_live = Some(now);
        }
    }
}

/// One live unit's answer channel: which of the two live calls it is.
pub(super) enum LiveOp {
    Segment(oneshot::Sender<Vec<Result<LocalActivity, DiarError>>>),
    Embed {
        items: Vec<MaskedItem>,
        reply: oneshot::Sender<Vec<Result<Vector, DiarError>>>,
    },
}

pub(super) struct LiveWork {
    pub(super) common: Common,
    pub(super) windows: Vec<Arc<[f32]>>,
    pub(super) op: LiveOp,
}

impl LiveWork {
    /// Cancelled, or nobody is waiting for the answer any more.
    pub(super) fn is_dead(&self) -> bool {
        self.common.cancel.is_cancelled()
            || match &self.op {
                LiveOp::Segment(r) => r.is_closed(),
                LiveOp::Embed { reply, .. } => reply.is_closed(),
            }
    }

    /// Fails the unit with `e` for every window or item.
    pub(super) fn fail(self, e: &DiarError) {
        match self.op {
            LiveOp::Segment(reply) => {
                let _ = reply.send(self.windows.iter().map(|_| Err(e.clone())).collect());
            }
            LiveOp::Embed { items, reply } => {
                let _ = reply.send(items.iter().map(|_| Err(e.clone())).collect());
            }
        }
    }
}

impl RunnerHandle {
    /// Live diarization: segments `windows` (each `window_samples` long) in one unit; one result
    /// per window. Dropping the future removes the work from the queue if it is still there.
    ///
    /// # Errors
    ///
    /// [`DiarError::QueueFull`] when the embed queue is full; [`DiarError::Cancelled`] and
    /// [`DiarError::RunnerStopped`] when the work does not run.
    pub async fn segment(
        &self,
        ctx: &JobCtx,
        windows: Vec<Arc<[f32]>>,
    ) -> Result<Vec<Result<LocalActivity, DiarError>>, DiarError> {
        let (reply, rx) = oneshot::channel();
        self.live(ctx, windows, LiveOp::Segment(reply), rx).await
    }

    /// Live diarization: one masked embedding per item, over `windows`, in one unit.
    ///
    /// # Errors
    ///
    /// As [`Self::segment`].
    pub async fn embed_masked(
        &self,
        ctx: &JobCtx,
        windows: Vec<Arc<[f32]>>,
        items: Vec<MaskedItem>,
    ) -> Result<Vec<Result<Vector, DiarError>>, DiarError> {
        let (reply, rx) = oneshot::channel();
        self.live(ctx, windows, LiveOp::Embed { items, reply }, rx)
            .await
    }

    async fn live<T>(
        &self,
        ctx: &JobCtx,
        windows: Vec<Arc<[f32]>>,
        op: LiveOp,
        rx: oneshot::Receiver<T>,
    ) -> Result<T, DiarError> {
        let inner = self
            .inner
            .live
            .get()
            .map_or(&*self.inner, |live| &*live.inner);
        let samples: usize = windows.iter().map(|w| w.len()).sum();
        let cost = AudioSeconds(samples as f64 / SAMPLE_RATE);
        let common = inner.common(ctx);
        let id = common.id;
        let work = Work::Live(LiveWork {
            common,
            windows,
            op,
        });
        inner.push(Kind::Embed, ctx, cost, work)?;
        let _guard = QueuedGuard {
            inner,
            id,
            kind: Kind::Embed,
        };
        tokio::select! {
            biased;
            () = ctx.cancel.cancelled() => Err(DiarError::Cancelled),
            r = rx => r.map_err(|_| DiarError::RunnerStopped),
        }
    }
}

impl<B: DiarBackend> Loop<B> {
    /// One live call as it came: the caller batched it across sessions already.
    pub(super) fn live_unit(&mut self, work: LiveWork) {
        if work.is_dead() {
            self.outcome(ModelOutcome::Cancelled);
            return;
        }
        if self.faulted {
            let e = self.fault_error();
            work.fail(&e);
            self.outcome(ModelOutcome::Failure);
            return;
        }
        let LiveWork {
            common,
            windows,
            op,
        } = work;
        let views: Vec<&[f32]> = windows.iter().map(|w| &w[..]).collect();
        let bytes: usize = views.iter().map(|w| w.len() * 4).sum();
        let started = Instant::now();
        let ok = match op {
            LiveOp::Segment(reply) => {
                let results = guarded(|| self.backend.segment(&views), views.len());
                self.finish_live(ModelOp::Segmentation, started, views.len(), &results);
                let ok = results.iter().all(Result::is_ok);
                let _ = reply.send(results);
                ok
            }
            LiveOp::Embed { items, reply } => {
                let results = guarded(|| self.backend.embed_masked(&views, &items), items.len());
                self.finish_live(ModelOp::Embedding, started, items.len(), &results);
                let ok = results.iter().all(Result::is_ok);
                let _ = reply.send(results);
                ok
            }
        };
        self.transfer.h2d(
            Some(&common.meter),
            Transfer {
                kind: TransferKind::Pcm,
                bytes: bytes as u64,
                mem: HostMemory::Upstream,
                stage: StageName::Diarization,
            },
        );
        self.outcome(if ok {
            ModelOutcome::Success
        } else {
            ModelOutcome::Failure
        });
        drop(common.hold);
    }

    fn finish_live<T>(
        &mut self,
        op: ModelOp,
        started: Instant,
        size: usize,
        results: &[Result<T, DiarError>],
    ) {
        self.compute(op, ModelPhase::Infer, started.elapsed().as_secs_f64());
        self.unit_counts(op, size);
        self.note_fault(results);
    }
}
