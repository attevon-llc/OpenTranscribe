//! Online diarization of live sessions on this engine: the live crate's
//! [`OnlineDiarizer`] over the speakrs runner that batch diarization, `Embed` and the
//! voiceprints already use, so a live centroid and a stored voiceprint share one embedding
//! space and one weight copy. Built only while the diarization models are loaded (the same
//! condition as the voiceprint matcher); otherwise live sessions run without speakers.
//!
//! Each of a tick's two model calls is a job of class `Live`, admitted for the seconds of audio
//! it carries and bounded by `live.diar.call_deadline_ms` (`tokio::time::timeout`; dropping the
//! call takes it off the runner's queue). Docs:
//! <https://docs.rs/tokio/1.54.1/tokio/time/fn.timeout.html>.

use std::sync::Arc;
use std::time::Duration;

use async_trait::async_trait;
use ot_engine_config::LiveDiarConfig;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{Admission, AudioSeconds, Class, FairnessKey, JobCtx, JobId, JobSpec};
use ot_engine_diar::types::EMBEDDING_DIM;
use ot_engine_diar::{DiarError, MaskedItem, RunnerHandle};
use ot_engine_live::diar::{
    ClusterConfig, ConsolidationSettings, LiveDiarModels, LocalSegmentation, MaskRequest,
    OnlineDiarizer, OnlineSettings,
};
use ot_engine_live::error::LiveError;
use ot_engine_live::parts::LiveDiarizer;
use tokio_util::sync::CancellationToken;

/// The online diarizer's settings from `[live.diar]`.
pub(crate) fn settings(cfg: &LiveDiarConfig) -> OnlineSettings {
    OnlineSettings {
        tick: Duration::from_millis(cfg.tick_ms.into()),
        step_ms: cfg.step_ms,
        latency_ms: cfg.latency_ms,
        cluster: ClusterConfig {
            tau_active: cfg.tau_active,
            rho_update: cfg.rho_update,
            delta_new: cfg.delta_new,
            max_speakers: (cfg.max_speakers > 0).then_some(cfg.max_speakers as usize),
        },
        max_windows_per_tick: cfg.max_windows_per_tick as usize,
        consolidation: cfg.consolidation.then(|| consolidation(cfg)),
    }
}

/// The consolidation settings of `[live.diar]`, whether or not it is on.
fn consolidation(cfg: &LiveDiarConfig) -> ConsolidationSettings {
    ConsolidationSettings {
        every_s: f64::from(cfg.consolidation_every_ms) / 1_000.0,
        span_s: f64::from(cfg.consolidation_span_ms) / 1_000.0,
        min_cosine: cfg.consolidation_min_cosine,
        margin: cfg.relabel_margin,
    }
}

/// The diarizer live sessions open, or `None` (and the reason in the log) when it cannot start.
pub(crate) fn diarizer(
    cfg: &LiveDiarConfig,
    runner: RunnerHandle,
    admission: &Admission,
    metrics: &Arc<EngineMetrics>,
) -> Option<Arc<dyn LiveDiarizer>> {
    let models = Arc::new(RunnerModels {
        runner,
        admission: admission.clone(),
        deadline: Duration::from_millis(cfg.call_deadline_ms.into()),
    });
    let rt = tokio::runtime::Handle::try_current().ok()?;
    match OnlineDiarizer::start(models, settings(cfg), Arc::clone(metrics), &rt) {
        Ok(d) => Some(Arc::new(d)),
        Err(e) => {
            tracing::error!(error = %e, "live diarization is off");
            None
        }
    }
}

/// The two live calls on the speakrs runner.
pub(crate) struct RunnerModels {
    runner: RunnerHandle,
    admission: Admission,
    deadline: Duration,
}

fn failed(e: &DiarError) -> LiveError {
    LiveError::Failed(e.to_string())
}

impl RunnerModels {
    /// A `Live` job for one call carrying `samples` of audio.
    fn job(&self, samples: usize) -> Result<JobCtx, LiveError> {
        let spec = JobSpec {
            id: JobId(uuid::Uuid::new_v4()),
            file_ref: uuid::Uuid::nil(),
            class: Class::Live,
            fairness: FairnessKey::default(),
            declared_duration: Some(AudioSeconds(samples as f64 / 16_000.0)),
            deadline: self.deadline,
            device_bytes: 0,
        };
        let permit = self
            .admission
            .try_admit(&spec)
            .map_err(|e| LiveError::Failed(e.to_string()))?;
        let (ctx, _progress) = JobCtx::new(
            &spec,
            &permit,
            CancellationToken::new(),
            tokio::time::Instant::now() + self.deadline,
        );
        Ok(ctx)
    }

    /// Runs `call` under the deadline; a late call is dropped (and so leaves the queue).
    async fn bounded<T>(
        &self,
        call: impl Future<Output = Result<T, DiarError>>,
    ) -> Result<T, LiveError> {
        tokio::time::timeout(self.deadline, call)
            .await
            .map_err(|_| LiveError::Failed("live diarization call past its deadline".into()))?
            .map_err(|e| failed(&e))
    }
}

/// A per-item failure is logged and left out; the tick goes on with the rest.
fn kept<T>(r: Result<T, DiarError>) -> Option<T> {
    r.inspect_err(|e| tracing::debug!(error = %e, "live diarization item failed"))
        .ok()
}

#[async_trait]
impl LiveDiarModels for RunnerModels {
    fn window_samples(&self) -> usize {
        self.runner.capabilities().window_samples
    }

    fn embedding_dim(&self) -> usize {
        EMBEDDING_DIM
    }

    async fn segment(
        &self,
        windows: Vec<Arc<[f32]>>,
    ) -> Result<Vec<Option<LocalSegmentation>>, LiveError> {
        let ctx = self.job(windows.iter().map(|w| w.len()).sum())?;
        let out = self.bounded(self.runner.segment(&ctx, windows)).await?;
        Ok(out
            .into_iter()
            .map(|r| {
                kept(r).map(|a| LocalSegmentation {
                    frames: a.frames,
                    speakers: a.speakers,
                    values: a.values,
                })
            })
            .collect())
    }

    async fn embed(
        &self,
        windows: Vec<Arc<[f32]>>,
        requests: Vec<MaskRequest>,
    ) -> Result<Vec<Option<Vec<f32>>>, LiveError> {
        let ctx = self.job(windows.iter().map(|w| w.len()).sum())?;
        let items = requests
            .into_iter()
            .map(|r| MaskedItem {
                window: r.window,
                mask: r.mask,
                clean_mask: r.clean_mask,
            })
            .collect();
        let out = self
            .bounded(self.runner.embed_masked(&ctx, windows, items))
            .await?;
        Ok(out
            .into_iter()
            .map(|r| kept(r).map(|v| v.to_vec()))
            .collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn shipped() -> LiveDiarConfig {
        use ot_engine_config::{LoadInputs, MapEnv};
        ot_engine_config::load(&LoadInputs {
            operator_file: None,
            env: &MapEnv::default(),
            gpu: None,
        })
        .unwrap()
        .config
        .live
        .diar
    }

    #[test]
    fn the_shipped_defaults_are_the_diarizers_coded_ones() {
        assert_eq!(settings(&shipped()), OnlineSettings::new());
        assert_eq!(consolidation(&shipped()), ConsolidationSettings::new());
    }

    #[test]
    fn turning_consolidation_on_hands_the_diarizer_its_settings() {
        let cfg = LiveDiarConfig {
            consolidation: true,
            consolidation_every_ms: 30_000,
            ..shipped()
        };
        let got = settings(&cfg).consolidation.unwrap();
        assert_eq!(
            got,
            ConsolidationSettings {
                every_s: 30.0,
                ..ConsolidationSettings::new()
            }
        );
    }

    /// The adapter over a runner on the scripted backend, and the runner (keep it alive).
    fn over_fake_runner() -> (RunnerModels, ot_engine_diar::Runner) {
        use ot_engine_core::admission::NoDeviceArena;
        use ot_engine_core::{AdmissionLimits, Readiness};
        use ot_engine_diar::RunnerConfig;
        use ot_engine_diar::fake::{FakeBackend, FakeLog, FakeScript};
        let metrics = Arc::new(EngineMetrics::default());
        let readiness = Readiness::new();
        readiness.set_ready();
        let runner = ot_engine_diar::Runner::spawn(
            FakeBackend::new(FakeScript::default(), FakeLog::new()),
            RunnerConfig {
                diar_queue_size: 2,
                embed_queue_size: 2,
                max_files_per_unit: 1,
                max_windows_per_unit: 8,
                diar_queue_delay: Duration::ZERO,
                embed_queue_delay: Duration::ZERO,
                finish_workers: 1,
                finish_capacity: 1,
                backfill_min_share: 0.0,
                live_reserve: Duration::ZERO,
                live_follow_up: ot_engine_diar::DEFAULT_LIVE_FOLLOW_UP,
            },
            Arc::clone(&metrics),
            readiness.fault_latch(),
            tokio::runtime::Handle::current(),
        )
        .unwrap();
        let admission = Admission::new(
            AdmissionLimits {
                max_audio_seconds_in_flight: 100.0,
                unknown_duration_s: 60.0,
            },
            readiness,
            Arc::new(NoDeviceArena),
            metrics,
        );
        let models = RunnerModels {
            runner: runner.handle(),
            admission,
            deadline: Duration::from_secs(5),
        };
        (models, runner)
    }

    #[tokio::test]
    async fn a_ticks_calls_reach_the_runner_as_live_jobs_and_come_back_as_plain_types() {
        let (models, runner) = over_fake_runner();
        assert_eq!(models.window_samples(), 160_000);
        let window: Arc<[f32]> = vec![ot_engine_diar::fake::voice(1); 160_000].into();
        let segs = models.segment(vec![Arc::clone(&window)]).await.unwrap();
        let seg = segs[0].as_ref().unwrap();
        assert_eq!((seg.frames, seg.speakers), (589, 3));
        assert!(seg.column(0).all(|v| v == 1.0));
        let request = MaskRequest {
            window: 0,
            mask: seg.column(0).collect(),
            clean_mask: seg.clean_column(0),
        };
        let embeds = models.embed(vec![window], vec![request]).await.unwrap();
        let v = embeds[0].as_ref().unwrap();
        assert_eq!(v.len(), EMBEDDING_DIM);
        assert_eq!(v.iter().position(|&x| x == 1.0), Some(1), "voice 1's axis");
        runner.shutdown().await;
    }

    #[tokio::test]
    async fn the_diarizer_starts_over_a_loaded_runner() {
        let (models, runner) = over_fake_runner();
        let metrics = Arc::new(EngineMetrics::default());
        let d = diarizer(
            &shipped(),
            models.runner.clone(),
            &models.admission,
            &metrics,
        );
        assert!(d.is_some());
        runner.shutdown().await;
    }

    #[test]
    fn a_cap_of_zero_is_no_cap() {
        let mut cfg = shipped();
        assert_eq!(settings(&cfg).cluster.max_speakers, None);
        cfg.max_speakers = 20;
        assert_eq!(settings(&cfg).cluster.max_speakers, Some(20));
    }
}
