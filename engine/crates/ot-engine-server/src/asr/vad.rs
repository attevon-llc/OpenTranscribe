//! The speech probabilities Whisper's planner windows a recording by: a Silero scan of the
//! job's PCM, driven from the blocking pool with its encoder passes on the engine's CPU pool
//! (`ot_engine_vad::silero`, "Threads"), from a small pool of loaded models (a model is built once
//! and reused across jobs, its state reset between recordings). With `[vad] device = "cuda"` a
//! batch scan's model is a view of the engine's one device copy (`SileroCuda`) instead, and live
//! sessions keep leasing CPU models ([`VadSource::load_live`]).
//!
//! A batch job's scan can start with the decode: [`VadPool::scan_growing`] follows the spool as
//! the decoder fills it, and [`VadPool::early`] hands the ingest the hook that starts it on the
//! blocking pool the moment the spool exists. The frames equal a scan of the finished spool bit
//! for bit (`ot-engine-vad`'s `tests/scan.rs`), so the windows planned from them do too.
//!
//! The scan plans the job's Whisper windows as it goes ([`PlanFeed`]): after every block the
//! planner gets the frames so far, and the windows it hands out go to the recogniser at once,
//! so recognition starts on the first windows while the scan runs (`recognise::stream`).
//!
//! A batch job's whole scan (for a growing one, from the first block to the last) is timed into
//! `ot_engine_stage_seconds{stage="vad"}`, each block a live session's endpointer pushes into
//! `ot_engine_live_vad_seconds`: one series holding both mixed 20 s scans with 30 ms pushes and
//! said nothing about either.

use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use ot_engine_asr::{WindowPlanner, WindowSpec};
use ot_engine_audio::spool::{PcmRead, Wait};
use ot_engine_core::metrics::{EngineMetrics, StageLabels};
use ot_engine_core::{EngineError, StageName};
use ot_engine_vad::{DEFAULT_BLOCK_FRAMES, FRAME_SAMPLES, VadError, VadFrames, VadModel, VadScan};
use tokio::sync::{mpsc, oneshot};
use tokio::task::JoinHandle;
use tokio_util::sync::CancellationToken;

use crate::ingest::PcmTap;

/// How long a growing scan waits for the writer before it looks at cancellation again.
const GROW_WAIT: Duration = Duration::from_millis(250);

/// The longest a growing scan goes without a new block. The decode has its own deadlines (first
/// audio, wall clock) and drops the writer when one fires, which ends the scan at once; this is
/// the backstop for a decoder that stays alive and silent.
const GROW_STALL: Duration = Duration::from_secs(300);

/// A finished scan, the wall time it took and what it cost.
#[derive(Debug)]
pub(crate) struct Scanned {
    /// The speech probabilities of the whole recording.
    pub frames: VadFrames,
    /// Seconds from the first block to the last.
    pub wall: Duration,
    /// Seconds the scan spent computing: its pushes, without the waits for the decoder.
    pub busy: Duration,
    /// CPU time of every thread that worked on it; far below `busy` means it waited for a CPU.
    pub cpu: Duration,
}

/// A scan running on the blocking pool.
pub(crate) type ScanTask = JoinHandle<Result<Scanned, EngineError>>;

/// What a scan hands the recogniser as it plans: the windows of each block, then the last ones.
#[derive(Debug)]
pub(crate) enum Planned {
    /// Windows the frames so far made final.
    Windows(Vec<WindowSpec>),
    /// The windows not handed out before, once the scan is complete; nothing follows.
    Last(Vec<WindowSpec>),
}

/// Messages a scan may queue ahead of the recogniser. A full queue never stops the scan: the
/// windows it could not send go with the next message (`PlanFeed::follow`).
const PLANNED_QUEUE: usize = 16;

/// The window planner a scan feeds after every block, and where its windows go.
pub(crate) struct PlanFeed {
    planner: Box<dyn WindowPlanner>,
    tx: mpsc::Sender<Planned>,
    /// Windows planned and not yet sent: the queue was full.
    unsent: Vec<WindowSpec>,
}

impl std::fmt::Debug for PlanFeed {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("PlanFeed")
            .field("unsent", &self.unsent.len())
            .finish_non_exhaustive()
    }
}

impl PlanFeed {
    /// A feed into `planner`, and the receiver of its windows.
    #[must_use]
    pub(crate) fn channel(planner: Box<dyn WindowPlanner>) -> (Self, mpsc::Receiver<Planned>) {
        let (tx, rx) = mpsc::channel(PLANNED_QUEUE);
        let feed = Self {
            planner,
            tx,
            unsent: Vec::new(),
        };
        (feed, rx)
    }

    /// Plans from the frames so far. The planner's windows equal planning the finished scan at
    /// once (`WindowPlanner`'s contract; `tests/whisper_plan.rs` for Whisper's): the complete
    /// frames get the push and `finish` a whole plan gets, the earlier pushes only hand out
    /// earlier what that plan holds.
    fn follow(&mut self, frames: &VadFrames, pcm: &dyn PcmRead) {
        let len = pcm.watermark();
        let mut windows = self.planner.push(frames, len);
        if frames.is_complete() {
            windows.extend(self.planner.finish(len));
        }
        self.unsent.extend(windows);
        if frames.is_complete() {
            let last = Planned::Last(std::mem::take(&mut self.unsent));
            if let Err(mpsc::error::TrySendError::Full(last)) = self.tx.try_send(last) {
                // Not reached: the scan is the only sender and keeps a slot free for this.
                let _ = self.tx.blocking_send(last);
            }
            return;
        }
        // One slot stays free for the last message, so the scan never waits for a recogniser
        // that is not reading yet (the job is still decoding): the windows wait in `unsent`.
        if self.unsent.is_empty() || self.tx.capacity() <= 1 {
            return;
        }
        let windows = Planned::Windows(std::mem::take(&mut self.unsent));
        if let Err(mpsc::error::TrySendError::Full(Planned::Windows(back))) =
            self.tx.try_send(windows)
        {
            self.unsent = back;
        }
        // A closed channel: the job ended, nobody wants the windows.
    }
}

/// A scan and the windows it plans, as the recogniser takes them.
#[derive(Debug)]
pub(crate) struct PlannedScan {
    /// The scan; its frames, wall and cost when it finishes.
    pub task: ScanTask,
    /// Its windows, block by block.
    pub windows: mpsc::Receiver<Planned>,
}

/// The scan a job's ingest starts when the decode starts; [`EarlyScan::started`] says whether it
/// did.
#[derive(Debug)]
pub(crate) struct EarlyScan {
    rx: oneshot::Receiver<ScanTask>,
    windows: mpsc::Receiver<Planned>,
}

impl EarlyScan {
    /// The running scan and its windows, or `None` when the ingest never offered its spool (a
    /// fake, a source that was already decoded).
    #[must_use]
    pub(crate) fn started(mut self) -> Option<PlannedScan> {
        let task = self.rx.try_recv().ok()?;
        Some(PlannedScan {
            task,
            windows: self.windows,
        })
    }
}

/// Where VAD models come from.
pub trait VadSource: Send + Sync + 'static {
    /// A fresh model for a batch job's scan.
    ///
    /// # Errors
    ///
    /// The model file is missing or does not verify, or its runtime cannot start.
    fn load(&self) -> Result<Box<dyn VadModel>, VadError>;

    /// Whether live sessions get other models than batch scans ([`Self::load_live`]); when not,
    /// the pool keeps one list of idle models for both.
    fn live_differs(&self) -> bool {
        false
    }

    /// A fresh model for a live session, whose endpointer pushes a few frames at a time, when
    /// [`Self::live_differs`]: the GPU scan's source gives the CPU port, where a 30 ms push costs
    /// microseconds instead of a device round trip.
    ///
    /// # Errors
    ///
    /// As [`Self::load`].
    fn load_live(&self) -> Result<Box<dyn VadModel>, VadError> {
        self.load()
    }
}

/// Which of a source's models a pool hands out.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Use {
    /// A batch job's scan ([`VadSource::load`]).
    Batch,
    /// A live session's endpointer ([`VadSource::load_live`]).
    Live,
}

/// Loaded models waiting for the next recording; at most `max_idle` of each use are kept.
pub struct VadPool {
    source: Box<dyn VadSource>,
    idle: Mutex<Vec<Box<dyn VadModel>>>,
    /// Live sessions' idle models when the source's differ ([`VadSource::live_differs`]).
    idle_live: Mutex<Vec<Box<dyn VadModel>>>,
    live_differs: bool,
    max_idle: usize,
    metrics: Option<Arc<EngineMetrics>>,
}

impl std::fmt::Debug for VadPool {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("VadPool")
            .field("max_idle", &self.max_idle)
            .finish_non_exhaustive()
    }
}

fn vad_error(e: VadError) -> EngineError {
    match e {
        VadError::ModelFile { .. } => EngineError::FailedPrecondition(e.to_string()),
        other => EngineError::Internal(format!("voice activity detection: {other}")),
    }
}

impl VadPool {
    /// A pool over `source` that loads one model now, so a model that cannot load is found at
    /// start and not on the first job.
    ///
    /// # Errors
    ///
    /// The first load's error.
    pub fn new(source: Box<dyn VadSource>, max_idle: usize) -> Result<Self, VadError> {
        let first = source.load()?;
        let live_differs = source.live_differs();
        Ok(Self {
            source,
            idle: Mutex::new(vec![first]),
            idle_live: Mutex::new(Vec::new()),
            live_differs,
            max_idle: max_idle.max(1),
            metrics: None,
        })
    }

    /// Times every scan into `metrics`' `vad` stage series and every live push into its live VAD
    /// series.
    #[cfg(any(test, feature = "whisper-cpu", feature = "native-whisper"))]
    #[must_use]
    pub(crate) fn timed(mut self, metrics: Arc<EngineMetrics>) -> Self {
        self.metrics = Some(metrics);
        self
    }

    fn observe(&self, scanned: &Scanned) {
        if let Some(m) = &self.metrics {
            m.stage_seconds
                .get_or_create(&StageLabels {
                    stage: StageName::Vad,
                })
                .observe(scanned.wall.as_secs_f64());
            m.vad_busy_seconds.observe(scanned.busy.as_secs_f64());
            m.vad_cpu_seconds.observe(scanned.cpu.as_secs_f64());
        }
    }

    fn observe_live(&self, started: Instant) {
        if let Some(m) = &self.metrics {
            m.live.vad_seconds.observe(started.elapsed().as_secs_f64());
        }
    }

    /// Lends a model for the length of a live session.
    ///
    /// # Errors
    ///
    /// The load's error when the pool is empty and the model cannot be built.
    pub(crate) fn lease(self: &Arc<Self>) -> Result<LeasedVad, VadError> {
        let model = self.take(Use::Live)?;
        Ok(LeasedVad {
            model: Some(model),
            pool: Arc::clone(self),
        })
    }

    fn idle(&self, using: Use) -> &Mutex<Vec<Box<dyn VadModel>>> {
        match using {
            Use::Live if self.live_differs => &self.idle_live,
            _ => &self.idle,
        }
    }

    fn take(&self, using: Use) -> Result<Box<dyn VadModel>, VadError> {
        let pooled = self
            .idle(using)
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .pop();
        match (pooled, using) {
            (Some(m), _) => Ok(m),
            (None, Use::Live) if self.live_differs => self.source.load_live(),
            (None, _) => self.source.load(),
        }
    }

    fn give_back(&self, using: Use, model: Box<dyn VadModel>) {
        let mut idle = self
            .idle(using)
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        if idle.len() < self.max_idle {
            idle.push(model);
        }
    }

    /// Scans the whole of a finished recording. Blocking: run it on the blocking pool.
    ///
    /// # Errors
    ///
    /// `CANCELLED` when `cancel` fires; the model's or the read's failure otherwise.
    pub(crate) fn scan(
        &self,
        pcm: &dyn PcmRead,
        cancel: &CancellationToken,
        feed: Option<PlanFeed>,
    ) -> Result<Scanned, EngineError> {
        self.run(pcm, cancel, false, feed)
    }

    /// Scans a recording while the decoder is still writing it, waiting (bounded, in slices) for
    /// each block. Blocking: run it on the blocking pool of a tokio runtime, which is where the
    /// wait for the writer is driven (`PcmRead::wait_for_more`).
    ///
    /// # Errors
    ///
    /// `CANCELLED` when `cancel` fires; `DEADLINE_EXCEEDED` when no block arrives for
    /// `GROW_STALL`; an internal error when the writer is dropped before it finishes (the
    /// decode failed, and that is the job's error); the model's or the read's failure otherwise.
    pub(crate) fn scan_growing(
        &self,
        pcm: &dyn PcmRead,
        cancel: &CancellationToken,
        feed: Option<PlanFeed>,
    ) -> Result<Scanned, EngineError> {
        self.run(pcm, cancel, true, feed)
    }

    fn run(
        &self,
        pcm: &dyn PcmRead,
        cancel: &CancellationToken,
        growing: bool,
        mut feed: Option<PlanFeed>,
    ) -> Result<Scanned, EngineError> {
        let started = Instant::now();
        let model = self.take(Use::Batch).map_err(vad_error)?;
        let mut scan = VadScan::new(model, DEFAULT_BLOCK_FRAMES);
        let mut last_block = Instant::now();
        let mut busy = Duration::ZERO;
        while !scan.is_finished() {
            if cancel.is_cancelled() {
                return Err(EngineError::Cancelled);
            }
            let pushed = Instant::now();
            let added = scan.step(pcm).map_err(vad_error)?;
            busy += pushed.elapsed();
            if added > 0 {
                if let Some(feed) = feed.as_mut() {
                    feed.follow(scan.frames(), pcm);
                }
                last_block = Instant::now();
                continue;
            }
            if !growing {
                return Err(EngineError::Internal(
                    "the VAD scan found the recording still being written".into(),
                ));
            }
            // Until the watermark holds one more whole frame.
            let seen = scan.frames().audio_samples() + FRAME_SAMPLES - 1;
            let waited = pcm
                .wait_for_more(seen, GROW_WAIT)
                .map_err(|e| EngineError::Internal(e.to_string()))?;
            match waited {
                Wait::Ready => {}
                Wait::TimedOut if last_block.elapsed() < GROW_STALL => {}
                Wait::TimedOut => return Err(EngineError::DeadlineExceeded),
                Wait::Ended => {
                    return Err(EngineError::Internal(
                        "the recording ended before the VAD scan finished it".into(),
                    ));
                }
            }
        }
        let cpu = scan.take_cpu_time();
        let (frames, model) = scan.into_parts();
        self.give_back(Use::Batch, model);
        let scanned = Scanned {
            frames,
            wall: started.elapsed(),
            busy,
            cpu,
        };
        self.observe(&scanned);
        Ok(scanned)
    }

    /// The hook that starts a growing scan of a job's spool when the ingest creates it, planning
    /// with `planner` as it goes, and the handle to collect the running scan from afterwards.
    #[must_use]
    pub(crate) fn early(
        self: &Arc<Self>,
        cancel: CancellationToken,
        planner: Box<dyn WindowPlanner>,
    ) -> (PcmTap, EarlyScan) {
        let (tx, rx) = oneshot::channel();
        let (feed, windows) = PlanFeed::channel(planner);
        // The tap is `Sync`; a planner is only `Send`, so it rides in a mutex until the tap runs.
        let feed = Mutex::new(feed);
        let pool = Arc::clone(self);
        let tap: PcmTap = Box::new(move |pcm| {
            let feed = feed.into_inner().unwrap_or_else(PoisonError::into_inner);
            let task =
                tokio::task::spawn_blocking(move || pool.scan_growing(&*pcm, &cancel, Some(feed)));
            // A job that already failed has dropped the receiver; the scan ends on its own when
            // the writer is dropped.
            let _ = tx.send(task);
        });
        (tap, EarlyScan { rx, windows })
    }
}

/// A model on loan from a [`VadPool`] for one live session; it goes back (state reset) when the
/// session ends, so a session costs a model load only when the pool is empty.
pub(crate) struct LeasedVad {
    model: Option<Box<dyn VadModel>>,
    pool: Arc<VadPool>,
}

impl std::fmt::Debug for LeasedVad {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LeasedVad")
            .field("leased", &self.model.is_some())
            .finish_non_exhaustive()
    }
}

impl VadModel for LeasedVad {
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
        let Some(m) = self.model.as_mut() else {
            return Err(VadError::Runtime("the leased model is gone".to_owned()));
        };
        let started = Instant::now();
        let out = m.push(pcm);
        self.pool.observe_live(started);
        out
    }

    fn reset(&mut self) {
        if let Some(m) = self.model.as_mut() {
            m.reset();
        }
    }
}

impl Drop for LeasedVad {
    fn drop(&mut self) {
        if let Some(mut m) = self.model.take() {
            m.reset();
            self.pool.give_back(Use::Live, m);
        }
    }
}

/// Silero v6 from the model file faster-whisper 1.2.1 ships, run natively on the CPU, or for
/// batch scans on the card (`[vad] device = "cuda"`).
#[cfg(any(feature = "whisper-cpu", feature = "native-whisper"))]
#[derive(Debug)]
pub(crate) struct SileroFile {
    /// The `.onnx` file (checked against its pinned sha256 at every load).
    pub model: std::path::PathBuf,
    /// The pool each scan's encoder passes run on (the VAD's encoder pool).
    pub compute: Arc<ot_cpu::Compute>,
    /// The pool whose thread runs each push's recurrence (the VAD's driver pool).
    pub driver: Arc<ot_cpu::Compute>,
    /// The engine's one device copy for batch scans, with its VRAM lease; `None` scans on the CPU.
    pub device: Option<SileroDevice>,
}

/// Silero on the card: one device copy every batch scan shares, and the lease that pays for it.
#[cfg(any(feature = "whisper-cpu", feature = "native-whisper"))]
#[derive(Debug)]
pub(crate) struct SileroDevice {
    /// The device copy ([`ot_engine_vad::silero::SileroCuda`]).
    pub model: Arc<ot_engine_vad::silero::SileroCuda>,
    /// Its share of the card's budget, never read: dropping it with the copy returns the bytes
    /// (a guard field, as `_stop` in ot-engine-text's service).
    pub _lease: ot_engine_gpu::governor::Lease,
}

#[cfg(any(feature = "whisper-cpu", feature = "native-whisper"))]
impl SileroFile {
    fn cpu(&self) -> Result<Box<dyn VadModel>, VadError> {
        Ok(Box::new(
            ot_engine_vad::silero::SileroV6::load(&self.model)?
                .on_pool(Arc::clone(&self.compute))
                .driven_by(Arc::clone(&self.driver)),
        ))
    }
}

#[cfg(any(feature = "whisper-cpu", feature = "native-whisper"))]
impl VadSource for SileroFile {
    fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
        match &self.device {
            Some(device) => Ok(Box::new(device.model.model())),
            None => self.cpu(),
        }
    }

    fn live_differs(&self) -> bool {
        self.device.is_some()
    }

    fn load_live(&self) -> Result<Box<dyn VadModel>, VadError> {
        self.cpu()
    }
}

#[cfg(test)]
mod tests {
    use ot_engine_asr::testing::FakePcm;
    use ot_engine_audio::spool::{PcmFormat, SpoolDir};
    use ot_engine_vad::testing::{RecurrentVad, ScriptedVad};

    use super::*;

    struct Scripted;

    impl VadSource for Scripted {
        fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
            Ok(Box::new(ScriptedVad::new(vec![0.9; 64])))
        }
    }

    fn vad_count(metrics: &EngineMetrics) -> Result<u64, Box<dyn std::error::Error>> {
        let text = metrics.render()?;
        let line = text
            .lines()
            .find(|l| l.starts_with(r#"ot_engine_stage_seconds_count{stage="vad"}"#))
            .ok_or("no vad series")?;
        Ok(line.rsplit(' ').next().ok_or("no value")?.parse()?)
    }

    #[test]
    fn a_batch_scan_counts_in_the_vad_series() -> Result<(), Box<dyn std::error::Error>> {
        let metrics = Arc::new(EngineMetrics::default());
        let pool = VadPool::new(Box::new(Scripted), 1)?.timed(Arc::clone(&metrics));
        assert_eq!(vad_count(&metrics)?, 0);
        let pcm = FakePcm::complete(vec![0.0; 16_000]);
        pool.scan(&pcm, &CancellationToken::new(), None)?;
        assert_eq!(vad_count(&metrics)?, 1);
        Ok(())
    }

    /// A scripted model that reports 7 ms of CPU per push.
    struct Costly(ScriptedVad, Duration);

    impl VadModel for Costly {
        fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
            self.1 += Duration::from_millis(7);
            self.0.push(pcm)
        }

        fn reset(&mut self) {
            self.0.reset();
        }

        fn take_cpu_time(&mut self) -> Duration {
            std::mem::take(&mut self.1)
        }
    }

    struct CostlySource;

    impl VadSource for CostlySource {
        fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
            Ok(Box::new(Costly(
                ScriptedVad::new(vec![0.9; 64]),
                Duration::ZERO,
            )))
        }
    }

    fn series(metrics: &EngineMetrics, name: &str) -> Result<f64, Box<dyn std::error::Error>> {
        let text = metrics.render()?;
        let line = text
            .lines()
            .find(|l| l.starts_with(name))
            .ok_or_else(|| format!("no {name}"))?;
        Ok(line.rsplit(' ').next().ok_or("no value")?.parse()?)
    }

    #[test]
    fn a_batch_scan_reports_its_busy_and_cpu_seconds() -> Result<(), Box<dyn std::error::Error>> {
        // One second of audio: 31 whole frames in one push, then the padded tail in another.
        let metrics = Arc::new(EngineMetrics::default());
        let pool = VadPool::new(Box::new(CostlySource), 1)?.timed(Arc::clone(&metrics));
        let pcm = FakePcm::complete(vec![0.0; 16_000]);
        let scanned = pool.scan(&pcm, &CancellationToken::new(), None)?;
        assert_eq!(scanned.cpu, Duration::from_millis(14), "two pushes of 7 ms");
        assert!(scanned.busy <= scanned.wall);
        assert_eq!(series(&metrics, "ot_engine_vad_cpu_seconds_count")?, 1.0);
        assert_eq!(series(&metrics, "ot_engine_vad_busy_seconds_count")?, 1.0);
        assert!((series(&metrics, "ot_engine_vad_cpu_seconds_sum")? - 0.014).abs() < 1e-9);
        // The model went back with its count taken: the next scan reports only its own.
        let again = pool.scan(&pcm, &CancellationToken::new(), None)?;
        assert_eq!(again.cpu, Duration::from_millis(14));
        Ok(())
    }

    fn live_vad_count(metrics: &EngineMetrics) -> Result<u64, Box<dyn std::error::Error>> {
        let text = metrics.render()?;
        let line = text
            .lines()
            .find(|l| l.starts_with("ot_engine_live_vad_seconds_count"))
            .ok_or("no live vad series")?;
        Ok(line.rsplit(' ').next().ok_or("no value")?.parse()?)
    }

    #[test]
    fn each_live_push_counts_in_the_live_vad_series_and_not_in_the_batch_stage()
    -> Result<(), Box<dyn std::error::Error>> {
        let metrics = Arc::new(EngineMetrics::default());
        let pool = Arc::new(VadPool::new(Box::new(Scripted), 1)?.timed(Arc::clone(&metrics)));
        let mut leased = pool.lease()?;
        leased.push(&[0.0; 512])?;
        leased.push(&[0.0; 1024])?;
        assert_eq!(live_vad_count(&metrics)?, 2);
        assert_eq!(
            vad_count(&metrics)?,
            0,
            "the batch stage holds whole-file scans only"
        );
        Ok(())
    }

    /// Batch models answer 0.9, live models 0.1: a GPU source's shape (the card for scans, the
    /// CPU port for live sessions).
    struct Split;

    impl VadSource for Split {
        fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
            Ok(Box::new(ScriptedVad::new(vec![0.9; 64])))
        }

        fn live_differs(&self) -> bool {
            true
        }

        fn load_live(&self) -> Result<Box<dyn VadModel>, VadError> {
            Ok(Box::new(ScriptedVad::new(vec![0.1; 64])))
        }
    }

    #[test]
    fn live_sessions_lease_the_live_model_and_scans_the_batch_one()
    -> Result<(), Box<dyn std::error::Error>> {
        let pool = Arc::new(VadPool::new(Box::new(Split), 2)?);
        for _ in 0..2 {
            // A model a session gives back is never handed to a scan, nor the other way round.
            let mut leased = pool.lease()?;
            assert_eq!(leased.push(&[0.0; 512])?, &[0.1]);
            drop(leased);
            let pcm = FakePcm::complete(vec![0.0; 1024]);
            let scanned = pool.scan(&pcm, &CancellationToken::new(), None)?;
            assert!(scanned.frames.probs().iter().all(|p| *p == 0.9));
        }
        Ok(())
    }

    struct Recurrent;

    impl VadSource for Recurrent {
        fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
            Ok(Box::new(RecurrentVad::default()))
        }
    }

    /// Uneven blocks of loud and quiet audio, as s16.
    fn blocks() -> Vec<Vec<i16>> {
        let sizes = [700, 4_096, 513, 20_000, 1, 9_999, 33_333, 16_000];
        sizes
            .iter()
            .enumerate()
            .map(|(i, &n)| {
                let amplitude: i32 = if i % 2 == 0 { 9_000 } else { 300 };
                (0..n)
                    .map(|j| {
                        let wave = i32::try_from((j * 7 + i * 13) % 200).unwrap_or(0) - 100;
                        i16::try_from(wave * amplitude / 100).unwrap_or(0)
                    })
                    .collect()
            })
            .collect()
    }

    fn bits(frames: &VadFrames) -> Vec<u32> {
        frames.probs().iter().map(|p| p.to_bits()).collect()
    }

    fn spool_dir(dir: &tempfile::TempDir) -> SpoolDir {
        SpoolDir::new(dir.path().to_path_buf(), 1 << 26, Duration::from_secs(5))
    }

    /// The decoder: appends `blocks` to `writer` with pauses between, then finishes the spool.
    async fn write_slowly(
        mut writer: ot_engine_audio::spool::SpoolWriter,
        blocks: Vec<Vec<i16>>,
    ) -> Result<ot_engine_audio::spool::PcmSpool, Box<dyn std::error::Error + Send + Sync>> {
        for block in &blocks {
            writer.append(block).await?;
            tokio::time::sleep(Duration::from_millis(15)).await;
        }
        Ok(writer.finish())
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn a_scan_that_follows_the_writer_gives_the_frames_of_the_finished_scan()
    -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
        let dir = tempfile::tempdir()?;
        let pool = Arc::new(VadPool::new(Box::new(Recurrent), 2)?);
        let mut writer = spool_dir(&dir).writer(PcmFormat::F32)?;
        let reader = Arc::new(writer.reader());
        let cancel = CancellationToken::new();

        // Today's scan on a spool that is still being written refuses.
        let blocks = blocks();
        writer.append(&blocks[0]).await?;
        let (p, r, c) = (Arc::clone(&pool), Arc::clone(&reader), cancel.clone());
        let refused = tokio::task::spawn_blocking(move || p.scan(&*r, &c, None)).await?;
        assert!(
            matches!(&refused, Err(EngineError::Internal(m)) if m.contains("still being written")),
            "{refused:?}"
        );

        // The growing scan starts before the rest is written and waits for it.
        let (p, r, c) = (Arc::clone(&pool), Arc::clone(&reader), cancel.clone());
        let growing = tokio::task::spawn_blocking(move || p.scan_growing(&*r, &c, None));
        let rest: Vec<Vec<i16>> = blocks[1..].to_vec();
        let spool = write_slowly(writer, rest).await?;
        let grown = growing.await??.frames;

        let whole = pool.scan(&spool, &cancel, None)?.frames;
        assert!(whole.probs().len() > 100);
        assert_eq!(bits(&grown), bits(&whole));
        assert_eq!(grown.audio_samples(), whole.audio_samples());
        Ok(())
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn a_growing_scan_stops_when_the_job_is_cancelled_or_the_writer_is_dropped()
    -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
        let dir = tempfile::tempdir()?;
        let pool = Arc::new(VadPool::new(Box::new(Recurrent), 2)?);

        let mut idle = spool_dir(&dir).writer(PcmFormat::F32)?;
        idle.append(&blocks()[0]).await?;
        let reader = Arc::new(idle.reader());
        let cancel = CancellationToken::new();
        let (p, c) = (Arc::clone(&pool), cancel.clone());
        let scan = tokio::task::spawn_blocking(move || p.scan_growing(&*reader, &c, None));
        tokio::time::sleep(Duration::from_millis(50)).await;
        cancel.cancel();
        let cancelled = tokio::time::timeout(Duration::from_secs(5), scan).await??;
        assert!(
            matches!(cancelled, Err(EngineError::Cancelled)),
            "{cancelled:?}"
        );

        let reader = Arc::new(idle.reader());
        let (p, c) = (Arc::clone(&pool), CancellationToken::new());
        let scan = tokio::task::spawn_blocking(move || p.scan_growing(&*reader, &c, None));
        drop(idle);
        let dropped = tokio::time::timeout(Duration::from_secs(5), scan).await??;
        assert!(
            matches!(dropped, Err(EngineError::Internal(_))),
            "{dropped:?}"
        );
        Ok(())
    }
}
