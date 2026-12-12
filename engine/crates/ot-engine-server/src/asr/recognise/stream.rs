//! Recognition overlapping the VAD scan: the scan plans the Whisper windows block by block
//! (`vad::PlanFeed`), and each window goes to the model as soon as the planner hands it out, so
//! the model decodes the first windows while the scan runs. Job wall goes from VAD + ASR to
//! about max(VAD, ASR).
//!
//! **Exact.** The windows, their order and every transcript byte equal those of the whole-scan
//! path: the planner hands out only windows no later frame changes (`WindowPlanner`), the
//! backend's open job decodes each window as one submission of all of them would
//! (`AsrBackend::open`), and results are put back in window order here as before.
//!
//! **Language identification.** Detection reads its probes from the first only until they fill
//! its 30 s (`LanguageIdentifier::probes_read`), so it runs as soon as the windows that fill it
//! are final, on exactly the probes it would read from the whole plan. A route that needs more
//! than the first windows (the probes spread over the recording that can overturn a route to
//! Parakeet, Parakeet's and the on-demand models' own planners) waits for the whole scan as
//! before.
//!
//! **Failures.** The VAD's error wins, as it did when recognition waited for the scan: an error
//! from recognition while the scan runs drops the open job (which abandons its windows), then
//! the scan is awaited and its error, if it has one, is the job's ([`PlanStream::prefer_scan_error`]).
//! Windows are handed over once each, checked in order; the seal carries the count, so a missing
//! result fails the job.
//!
//! Patterns: `tokio::select!` over the result stream and the plan, both cancel safe
//! (`mpsc::Receiver::recv` is; tokio docs, "Cancel safety" of `select!`); bounded channels
//! (`tokio::sync::mpsc::channel`), the scan never waiting on the recogniser (`PlanFeed`).

use std::collections::BTreeMap;
use std::sync::Arc;
use std::time::Instant;

use ot_engine_asr::{
    LanguageIdentifier, PcmRead, WindowOutcome, WindowResult, WindowSpec, window_channel,
};
use ot_engine_core::{EngineError, JobCtx, StageName};
use ot_engine_proto::v1 as pb;
use ot_engine_vad::{FRAME_SAMPLES, VadFrames};
use tokio::sync::mpsc;

use super::{Decoding, Recogniser, Run, segment};
use crate::asr::vad::{Planned, PlannedScan, ScanTask};

/// Where the scan is.
#[derive(Debug)]
enum Scan {
    Running(ScanTask),
    Done(Arc<VadFrames>),
    Failed(EngineError),
}

/// A job's scan as recognition reads it: the windows planned so far and, once it ends, its
/// frames or its error.
#[derive(Debug)]
pub(super) struct PlanStream {
    rx: mpsc::Receiver<Planned>,
    receiving: bool,
    last: bool,
    windows: Vec<WindowSpec>,
    scan: Scan,
    /// When recognition had work: the first window, or the end of a plan without one.
    first_at: Option<Instant>,
}

impl PlanStream {
    pub(super) fn new(planned: PlannedScan) -> Self {
        Self {
            rx: planned.windows,
            receiving: true,
            last: false,
            windows: Vec::new(),
            scan: Scan::Running(planned.task),
            first_at: None,
        }
    }

    /// Every window planned so far, in order.
    pub(super) fn windows(&self) -> &[WindowSpec] {
        &self.windows
    }

    /// Whether the last windows have arrived: the plan is complete.
    fn is_last(&self) -> bool {
        self.last
    }

    /// Seconds since recognition had work (the `asr` stage), 0 if it never had.
    pub(super) fn asr_seconds(&self) -> f64 {
        self.first_at.map_or(0.0, |t| t.elapsed().as_secs_f64())
    }

    /// Takes the next message of the scan; `false` once the scan has stopped sending (it
    /// finished, or failed). Cancel safe: the only await is the channel's.
    async fn recv(&mut self) -> Result<bool, EngineError> {
        if !self.receiving {
            return Ok(false);
        }
        let Some(planned) = self.rx.recv().await else {
            self.receiving = false;
            self.first_at.get_or_insert_with(Instant::now);
            return Ok(false);
        };
        let windows = match planned {
            Planned::Windows(w) => w,
            Planned::Last(w) => {
                self.last = true;
                w
            }
        };
        for w in windows {
            if w.index as usize != self.windows.len() {
                return Err(EngineError::Internal(format!(
                    "the planner handed out window {} after {} windows",
                    w.index,
                    self.windows.len()
                )));
            }
            self.first_at.get_or_insert_with(Instant::now);
            self.windows.push(w);
        }
        if self.last {
            self.first_at.get_or_insert_with(Instant::now);
        }
        Ok(true)
    }

    /// Waits for the whole plan and the scan's end: the frames, or the scan's error. The first
    /// time it succeeds it logs the scan and records the `vad` stage on the job.
    ///
    /// # Errors
    ///
    /// The scan's (`VadPool::scan`), or an internal error for a scan that ended without its
    /// last windows or out of order.
    pub(super) async fn finish(&mut self, ctx: &JobCtx) -> Result<Arc<VadFrames>, EngineError> {
        while self.recv().await? {}
        match &self.scan {
            Scan::Done(frames) => return Ok(Arc::clone(frames)),
            Scan::Failed(e) => return Err(e.clone()),
            Scan::Running(_) => {}
        }
        // Replaced below with the outcome.
        let awaiting = Scan::Failed(EngineError::Internal(
            "the VAD scan is being awaited".into(),
        ));
        let Scan::Running(task) = std::mem::replace(&mut self.scan, awaiting) else {
            return Err(EngineError::Internal(
                "the VAD scan is being awaited".into(),
            ));
        };
        let outcome = task
            .await
            .map_err(|e| EngineError::Internal(format!("the VAD scan task failed: {e}")))
            .and_then(|r| r)
            .and_then(|scanned| {
                if self.last {
                    Ok(scanned)
                } else {
                    Err(EngineError::Internal(
                        "the VAD scan ended without its last windows".into(),
                    ))
                }
            });
        match outcome {
            Ok(scanned) => {
                tracing::info!(
                    job = %ctx.id,
                    wall_s = scanned.wall.as_secs_f64(),
                    busy_s = scanned.busy.as_secs_f64(),
                    cpu_s = scanned.cpu.as_secs_f64(),
                    frames = scanned.frames.len(),
                    "vad scan"
                );
                ctx.meter
                    .add_stage(StageName::Vad, scanned.wall.as_secs_f64());
                let frames = Arc::new(scanned.frames);
                self.scan = Scan::Done(Arc::clone(&frames));
                Ok(frames)
            }
            Err(e) => {
                self.scan = Scan::Failed(e.clone());
                Err(e)
            }
        }
    }

    /// The job's error when recognition failed with `e`: the scan's, if it fails, as when
    /// recognition only started after it (the scan has all of the audio by now, so the wait is
    /// its compute, bounded).
    pub(super) async fn prefer_scan_error(&mut self, ctx: &JobCtx, e: EngineError) -> EngineError {
        match self.finish(ctx).await {
            Ok(_) => e,
            Err(vad) => vad,
        }
    }

    /// The probes `lid` reads, as soon as the windows planned so far hold them; the whole plan
    /// when they never do. `need_speech`: wait for a first window or the end of the plan, for a
    /// caller that routes a file without speech differently.
    ///
    /// # Errors
    ///
    /// As [`Self::finish`], when the whole plan is needed.
    pub(super) async fn probes(
        &mut self,
        ctx: &JobCtx,
        lid: &dyn LanguageIdentifier,
        need_speech: bool,
    ) -> Result<Vec<WindowSpec>, EngineError> {
        loop {
            let known = !(need_speech && self.windows.is_empty());
            if known
                && let Some(k) = lid.probes_read(&self.windows)
                && k <= self.windows.len()
            {
                return Ok(self.windows[..k].to_vec());
            }
            if self.last || !self.receiving {
                self.finish(ctx).await?;
                return Ok(self.windows.clone());
            }
            self.recv().await?;
        }
    }
}

/// A job's results, put back in window order ("Results reorder on the host"). It holds only
/// results ahead of the next one, at most as many as windows were handed over. An index out of
/// range or arriving twice breaks the backend's contract and fails the job.
#[derive(Debug, Default)]
pub(super) struct InOrder {
    held: BTreeMap<usize, WindowResult>,
    segments: Vec<pb::Segment>,
    next: usize,
    early: usize,
}

impl InOrder {
    /// Takes one outcome of the first `handed` windows.
    pub(super) fn take(
        &mut self,
        outcome: WindowOutcome,
        handed: usize,
        ctx: &JobCtx,
        decoding: &Decoding,
    ) -> Result<(), EngineError> {
        let window = outcome.map_err(|f| EngineError::from(f.error))?;
        decoding.fire();
        let index = window.index as usize;
        if index < self.next || index >= handed || self.held.contains_key(&index) {
            tracing::warn!(job = %ctx.id, index, windows = handed, "a window result arrived twice or out of range");
            return Err(EngineError::Internal(format!(
                "window {index} arrived twice or outside the job's {handed} windows"
            )));
        }
        self.early += usize::from(index != self.next);
        self.held.insert(index, window);
        while let Some(window) = self.held.remove(&self.next) {
            self.segments
                .extend(window.segments.as_slice().iter().map(segment));
            self.next += 1;
        }
        Ok(())
    }

    /// Every segment in window order, once the stream has ended, if all `n` windows answered.
    pub(super) fn finish(self, n: usize, ctx: &JobCtx) -> Result<Vec<pb::Segment>, EngineError> {
        if self.early > 0 {
            tracing::debug!(job = %ctx.id, early = self.early, windows = n, "window results reordered");
        }
        if self.next != n && !ctx.cancel.is_cancelled() {
            tracing::warn!(job = %ctx.id, done = self.next, held = self.held.len(), windows = n, "the recogniser stopped before every window was answered");
            return Err(EngineError::Unavailable(format!(
                "the recogniser stopped after {} of {n} windows",
                self.next
            )));
        }
        Ok(self.segments)
    }
}

/// Room for every result of a recording of `pcm`'s length, so the backend's shared delivery
/// thread never waits on this job's reader: each window starts a speech chunk of its own, and a
/// chunk starts on a VAD frame (fixed windows are longer still), so there is at most one window
/// per frame, plus the padded tail. The channel allocates as results arrive, not up front.
fn result_room(pcm: &dyn PcmRead) -> usize {
    usize::try_from(pcm.watermark() / FRAME_SAMPLES)
        .unwrap_or(usize::MAX)
        .saturating_add(2)
}

impl Recogniser {
    /// Decodes on the installed Whisper model, handing each window over as the plan grows; a
    /// backend that takes a job only whole gets it once the plan is complete
    /// ([`Recogniser::decode`]).
    pub(super) async fn decode_streamed(
        &self,
        run: Run,
        plan: &mut PlanStream,
    ) -> Result<Vec<pb::Segment>, EngineError> {
        while plan.windows().is_empty() && plan.recv().await? {}
        if plan.windows().is_empty() {
            // No speech: nothing to submit, as before.
            plan.finish(&run.ctx).await?;
            return self.decode(run, &self.backend, Vec::new()).await;
        }
        let Run {
            ctx,
            pcm,
            opts,
            decoding,
        } = run;
        let (sink, mut stream) = window_channel(result_room(&*pcm));
        let spool: Arc<dyn PcmRead> = Arc::clone(&pcm) as Arc<dyn PcmRead>;
        let Some(mut job) = self.backend.open(&ctx, spool, &opts, sink)? else {
            plan.finish(&ctx).await?;
            let run = Run {
                ctx,
                pcm,
                opts,
                decoding,
            };
            return self
                .decode(run, &self.backend, plan.windows().to_vec())
                .await;
        };
        let mut order = InOrder::default();
        let (mut handed, mut results_open) = (0, true);
        while !plan.is_last() && plan.receiving {
            if handed < plan.windows().len() {
                job.add(plan.windows()[handed..].to_vec())?;
                handed = plan.windows().len();
            }
            tokio::select! {
                outcome = stream.recv(), if results_open => match outcome {
                    Some(outcome) => order.take(outcome, handed, &ctx, &decoding)?,
                    None => results_open = false,
                },
                more = plan.recv() => {
                    more?;
                }
            }
        }
        // An error here drops the job unsealed, which abandons its windows.
        plan.finish(&ctx).await?;
        let n = plan.windows().len();
        job.seal(plan.windows()[handed..].to_vec())?;
        if results_open {
            while let Some(outcome) = stream.recv().await {
                order.take(outcome, n, &ctx, &decoding)?;
            }
        }
        let segments = order.finish(n, &ctx);
        if ctx.cancel.is_cancelled() {
            return Err(EngineError::Cancelled);
        }
        segments
    }
}

#[cfg(test)]
#[path = "stream_tests.rs"]
mod tests;
