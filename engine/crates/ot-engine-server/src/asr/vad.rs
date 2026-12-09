//! The speech probabilities Whisper's planner windows a recording by: a Silero scan of the
//! job's PCM, driven from the blocking pool with its encoder passes on the engine's CPU pool
//! (`ot_engine_vad::silero`, "Threads"), from a small pool of loaded models (a model is built once
//! and reused across jobs, its state reset between recordings).
//!
//! A batch job's whole scan is timed into `ot_engine_stage_seconds{stage="vad"}`, each block a
//! live session's endpointer pushes into `ot_engine_live_vad_seconds`: one series holding both
//! mixed 20 s scans with 30 ms pushes and said nothing about either.

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Instant;

use ot_engine_audio::spool::PcmRead;
use ot_engine_core::metrics::{EngineMetrics, StageLabels};
use ot_engine_core::{EngineError, StageName};
use ot_engine_vad::{DEFAULT_BLOCK_FRAMES, VadError, VadFrames, VadModel, VadScan};
use tokio_util::sync::CancellationToken;

/// Where VAD models come from.
pub trait VadSource: Send + Sync + 'static {
    /// A fresh model.
    ///
    /// # Errors
    ///
    /// The model file is missing or does not verify, or its runtime cannot start.
    fn load(&self) -> Result<Box<dyn VadModel>, VadError>;
}

/// Loaded models waiting for the next recording; at most `max_idle` are kept.
pub struct VadPool {
    source: Box<dyn VadSource>,
    idle: Mutex<Vec<Box<dyn VadModel>>>,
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
        Ok(Self {
            source,
            idle: Mutex::new(vec![first]),
            max_idle: max_idle.max(1),
            metrics: None,
        })
    }

    /// Times every scan into `metrics`' `vad` stage series and every live push into its live VAD
    /// series.
    #[must_use]
    pub fn timed(mut self, metrics: Arc<EngineMetrics>) -> Self {
        self.metrics = Some(metrics);
        self
    }

    fn observe(&self, started: Instant) {
        if let Some(m) = &self.metrics {
            m.stage_seconds
                .get_or_create(&StageLabels {
                    stage: StageName::Vad,
                })
                .observe(started.elapsed().as_secs_f64());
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
    pub fn lease(self: &Arc<Self>) -> Result<LeasedVad, VadError> {
        let model = self.take()?;
        Ok(LeasedVad {
            model: Some(model),
            pool: Arc::clone(self),
        })
    }

    fn take(&self) -> Result<Box<dyn VadModel>, VadError> {
        let pooled = self
            .idle
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .pop();
        match pooled {
            Some(m) => Ok(m),
            None => self.source.load(),
        }
    }

    fn give_back(&self, model: Box<dyn VadModel>) {
        let mut idle = self.idle.lock().unwrap_or_else(PoisonError::into_inner);
        if idle.len() < self.max_idle {
            idle.push(model);
        }
    }

    /// Scans the whole of a finished recording. Blocking: run it on the blocking pool.
    ///
    /// # Errors
    ///
    /// `CANCELLED` when `cancel` fires; the model's or the read's failure otherwise.
    pub fn scan(
        &self,
        pcm: &dyn PcmRead,
        cancel: &CancellationToken,
    ) -> Result<VadFrames, EngineError> {
        let started = Instant::now();
        let model = self.take().map_err(vad_error)?;
        let mut scan = VadScan::new(model, DEFAULT_BLOCK_FRAMES);
        while !scan.is_finished() {
            if cancel.is_cancelled() {
                return Err(EngineError::Cancelled);
            }
            if scan.advance(pcm).map_err(vad_error)? == 0 && !scan.is_finished() {
                return Err(EngineError::Internal(
                    "the VAD scan found the recording still being written".into(),
                ));
            }
        }
        let (frames, model) = scan.into_parts();
        self.give_back(model);
        self.observe(started);
        Ok(frames)
    }
}

/// A model on loan from a [`VadPool`] for one live session; it goes back (state reset) when the
/// session ends, so a session costs a model load only when the pool is empty.
pub struct LeasedVad {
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
            self.pool.give_back(m);
        }
    }
}

/// Silero v6 from the model file faster-whisper 1.2.1 ships, run natively on the CPU.
#[derive(Debug)]
pub struct SileroFile {
    /// The `.onnx` file (checked against its pinned sha256 at every load).
    pub model: std::path::PathBuf,
    /// The pool each scan's encoder passes run on (the engine's one CPU pool).
    pub compute: Arc<ot_cpu::Compute>,
}

impl VadSource for SileroFile {
    fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
        Ok(Box::new(
            ot_engine_vad::silero::SileroV6::load(&self.model)?.on_pool(Arc::clone(&self.compute)),
        ))
    }
}

#[cfg(test)]
mod tests {
    use ot_engine_asr::testing::FakePcm;
    use ot_engine_vad::testing::ScriptedVad;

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
        pool.scan(&pcm, &CancellationToken::new())?;
        assert_eq!(vad_count(&metrics)?, 1);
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
}
