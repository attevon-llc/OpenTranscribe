//! The runner's live units (L4-C): one tick of live diarization, the segmentation of every
//! session's window or the masked embeddings of their local speakers, as one backend call. The
//! caller has already batched every session into the unit, so it never waits for company.

use std::sync::Arc;
use std::time::Instant;

use ot_engine_core::metrics::{ModelOp, ModelOutcome, ModelPhase};
use ot_engine_core::transfer::{HostMemory, TransferKind};
use ot_engine_core::{AudioSeconds, JobCtx, StageName};
use tokio::sync::oneshot;

use super::{Common, Kind, Loop, QueuedGuard, RunnerHandle, SAMPLE_RATE, Work, guarded};
use crate::backend::DiarBackend;
use crate::error::DiarError;
use crate::live::{LocalActivity, MaskedItem};
use crate::types::Vector;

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
        let inner = &*self.inner;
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
            TransferKind::Pcm,
            bytes as u64,
            HostMemory::Upstream,
            StageName::Diarization,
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
