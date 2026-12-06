//! Loading speakrs from the engine configuration into a running runner.
//!
//! The configuration has been checked for pending values before `serve` gets here, so a value
//! that is still pending is reported as the reason the models are not ready, not guessed.
//! CUDA modes open the card the process sees as ordinal 0 (one process per card; the container
//! or `CUDA_VISIBLE_DEVICES` picks the host card), with host card 0 refused, and lease the
//! model's VRAM from the ledger before loading.

#[cfg(not(any(feature = "cpu", feature = "cuda-rtx30", feature = "cuda")))]
pub use none::load_from_config;

#[cfg(not(any(feature = "cpu", feature = "cuda-rtx30", feature = "cuda")))]
mod none {
    use super::super::Wiring;
    use crate::routes::RouteCtx;

    /// Loads and starts speakrs for the registration.
    ///
    /// # Errors
    ///
    /// Always: this build has no backend.
    pub fn load_from_config(_ctx: &RouteCtx<'_>) -> Result<Wiring, String> {
        Err(
            "this build has no diarization backend: build ot-engine-server with the cpu, \
             cuda-rtx30 or cuda feature"
                .into(),
        )
    }
}

#[cfg(any(feature = "cpu", feature = "cuda-rtx30", feature = "cuda"))]
pub use real::load_from_config;

#[cfg(any(feature = "cpu", feature = "cuda-rtx30", feature = "cuda"))]
mod real {
    use std::path::PathBuf;
    use std::sync::Arc;
    use std::time::{Duration, SystemTime};

    use ot_engine_config::{
        EngineConfig, MathMode, Residency as CfgResidency, Resolvable, SpeakrsConfig, SpeakrsMode,
        WindowRule as CfgRule,
    };
    use ot_engine_core::metrics::{EngineMetrics, ModelLabel, ModelLabels};
    use ot_engine_diar::embed::WindowRule;
    use ot_engine_diar::load::{self, LoadSpec, Math, Mode};
    use ot_engine_diar::{Runner, RunnerConfig};
    use ot_engine_gpu::{
        CudaDevice, EvictingGovernor, Governor, ModelId, Residency, VramBudget, VramProbe,
    };

    use super::super::{EmbedLimits, MODEL_ID, ModelInfo, PipelineSizes, Wiring};
    use crate::card_rules::CardRules;
    use crate::gpu_glue::MetricsSink;
    use crate::ingest::Ingest;
    use crate::ingest::audio::AudioIngest;
    use crate::routes::RouteCtx;

    const MIB: u64 = 1024 * 1024;

    fn need<T: Copy>(key: &str, value: &Resolvable<T>) -> Result<T, String> {
        match value {
            Resolvable::Value(v) => Ok(*v),
            Resolvable::Pending(row) => Err(format!(
                "{key} is still pending the measurement row {row}; fill it in the profile"
            )),
        }
    }

    const fn mode(m: SpeakrsMode) -> Mode {
        match m {
            SpeakrsMode::Cuda => Mode::Cuda,
            SpeakrsMode::CudaFast => Mode::CudaFast,
            SpeakrsMode::Cpu => Mode::Cpu,
        }
    }

    const fn math(m: MathMode) -> Math {
        match m {
            MathMode::Fp32 => Math::Fp32,
            MathMode::Tf32 => Math::Tf32,
        }
    }

    const fn rule(r: CfgRule) -> WindowRule {
        match r {
            CfgRule::TileTo10s => WindowRule::TileTo10s,
            CfgRule::NativeLength => WindowRule::NativeLength,
        }
    }

    fn count(key: &str, v: u32) -> Result<usize, String> {
        usize::try_from(v).map_err(|_| format!("{key} = {v} does not fit in memory"))
    }

    /// The card and its governor, for a CUDA mode; overruns and loads go to `metrics`.
    fn ledger(
        cfg: &EngineConfig,
        metrics: &Arc<EngineMetrics>,
    ) -> Result<(Arc<CudaDevice>, Arc<EvictingGovernor>), String> {
        let selected = CardRules::from_config(&cfg.gpu)
            .map_err(|e| e.to_string())?
            .resolve_system(0)
            .map_err(|e| format!("the card cannot be selected: {e}"))?;
        let device = Arc::new(
            CudaDevice::open(&selected).map_err(|e| format!("cannot open the card: {e}"))?,
        );
        let budget = VramBudget {
            vram_budget_mb: need("gpu.vram_budget_mb", &cfg.gpu.vram_budget_mb)?,
            headroom_mb: need("gpu.headroom_mb", &cfg.gpu.headroom_mb)?,
            reserved_external_mb: need("gpu.reserved_external_mb", &cfg.gpu.reserved_external_mb)?,
            pcm_arena_mb: cfg.gpu.pcm_arena_mb,
        };
        let probe: Arc<dyn VramProbe> = device.clone();
        let ledger = EvictingGovernor::new(budget, probe)
            .map_err(|e| format!("the VRAM budget is not usable: {e}"))?
            .with_events(Arc::new(MetricsSink(Arc::clone(metrics))));
        Ok((device, Arc::new(ledger)))
    }

    fn spec(m: &SpeakrsConfig) -> Result<LoadSpec, String> {
        let k = "models.speakrs-community1";
        let tune = PathBuf::from(&m.tune_file);
        Ok(LoadSpec {
            model: ModelId::new(MODEL_ID),
            dir: PathBuf::from(&m.dir),
            mode: mode(m.mode),
            segmentation_math: math(m.segmentation_math),
            embedding_math: math(need(&format!("{k}.embedding_math"), &m.embedding_math)?),
            graphs: m.graphs,
            tune_file: tune.is_file().then_some(tune),
            weights_bytes: need(&format!("{k}.vram.weights_mb"), &m.vram.weights_mb)? * MIB,
            workspace_bytes: need(&format!("{k}.vram.workspace_mb"), &m.vram.workspace_mb)? * MIB,
            residency: match m.residency {
                CfgResidency::Pinned => Residency::Pinned,
                CfgResidency::Lazy => Residency::Lazy,
            },
        })
    }

    fn runner_config(cfg: &EngineConfig) -> Result<RunnerConfig, String> {
        let m = &cfg.models.speakrs_community1;
        let k = "models.speakrs-community1";
        let cores = std::thread::available_parallelism().map_or(1, usize::from);
        Ok(RunnerConfig {
            diar_queue_size: count("diar.queue_size", m.diar.queue_size)?,
            embed_queue_size: count("embed.queue_size", m.embed.queue_size)?,
            max_files_per_unit: count(
                "diar.max_files_per_unit",
                need(
                    &format!("{k}.diar.max_files_per_unit"),
                    &m.diar.max_files_per_unit,
                )?,
            )?,
            max_windows_per_unit: count(
                "embed.max_windows_per_unit",
                need(
                    &format!("{k}.embed.max_windows_per_unit"),
                    &m.embed.max_windows_per_unit,
                )?,
            )?,
            diar_queue_delay: Duration::from_micros(u64::from(need(
                &format!("{k}.diar.max_queue_delay_us"),
                &m.diar.max_queue_delay_us,
            )?)),
            embed_queue_delay: Duration::from_micros(u64::from(need(
                &format!("{k}.embed.max_queue_delay_us"),
                &m.embed.max_queue_delay_us,
            )?)),
            finish_workers: (cores / 4).clamp(1, 4),
            finish_capacity: count("pipeline.edges.diar_post", cfg.pipeline.edges.diar_post)?,
            backfill_min_share: cfg.admission.backfill_min_share,
        })
    }

    /// Loads and starts speakrs for the registration.
    ///
    /// # Errors
    ///
    /// The reason the models cannot be made ready.
    pub fn load_from_config(ctx: &RouteCtx<'_>) -> Result<Wiring, String> {
        let cfg = &ctx.settings.config;
        let m = &cfg.models.speakrs_community1;
        let spec = spec(m)?;
        let runner_cfg = runner_config(cfg)?;
        let sizes = PipelineSizes {
            head: count(
                "pipeline.edges.fetch_decode",
                cfg.pipeline.edges.fetch_decode,
            )?,
            decode_diar: count("pipeline.edges.decode_diar", cfg.pipeline.edges.decode_diar)?,
            diar_post: count("pipeline.edges.diar_post", cfg.pipeline.edges.diar_post)?,
            diar_workers: runner_cfg.diar_queue_size,
            embed_workers: runner_cfg.embed_queue_size.min(64),
            ingest_workers: count(
                "decode.concurrency",
                need("decode.concurrency", &cfg.decode.concurrency)?,
            )?,
        };
        let embed = EmbedLimits {
            max_windows_per_unit: runner_cfg.max_windows_per_unit,
            max_windows_per_request: count(
                "embed.max_windows_per_request",
                m.embed.max_windows_per_request,
            )?,
        };
        let window_rule = rule(need(
            "models.speakrs-community1.embed.window_rule",
            &m.embed.window_rule,
        )?);

        let device_ledger = if matches!(m.mode, SpeakrsMode::Cpu) {
            None
        } else {
            Some(ledger(cfg, ctx.metrics)?)
        };
        let governor: Option<&dyn Governor> =
            device_ledger.as_ref().map(|(_, l)| &**l as &dyn Governor);
        let probe: Option<&dyn VramProbe> =
            device_ledger.as_ref().map(|(d, _)| &**d as &dyn VramProbe);
        let ingest: Arc<dyn Ingest> =
            Arc::new(AudioIngest::from_config(cfg, Arc::clone(ctx.metrics))?);
        let (backend, report) = load::load(&spec, governor, probe).map_err(|e| e.to_string())?;
        report_lease_error(ctx, report.lease_error_bytes, report.leased_bytes);
        if spec.tune_file.is_some() && !report.tune_file_active {
            tracing::warn!(
                tune_file = %m.tune_file,
                "SPEAKRS_CUDA_TUNE_FILE does not name the configured tune file; speakrs ignores it"
            );
        }
        let info = ModelInfo {
            caps: ot_engine_diar::DiarBackend::capabilities(&backend).clone(),
            models_dir: spec.dir.display().to_string(),
            verified_at: SystemTime::now(),
        };
        let runner = Runner::spawn(
            backend,
            runner_cfg,
            Arc::clone(ctx.metrics),
            ctx.readiness.fault_latch(),
            tokio::runtime::Handle::current(),
        )
        .map_err(|e| e.to_string())?;
        Ok(Wiring {
            runner: runner.handle(),
            owner: Some(runner),
            ingest: Some(ingest),
            info,
            window_rule,
            embed,
            sizes,
            // The production classifier is the `GenderClassifier` implementation lane RF-E5
            // builds on `ot-encoder` (family `wav2vec2`); until it is constructed here, a
            // request for gender is answered without genders and `/healthz` reports
            // `models_gender: false`.
            gender: None,
        })
    }

    /// Exports `ot_engine_vram_lease_error_bytes` and warns above 10% of what was leased.
    fn report_lease_error(ctx: &RouteCtx<'_>, error: Option<i64>, leased: (u64, u64)) {
        let Some(error) = error else { return };
        ctx.metrics
            .vram_lease_error_bytes
            .get_or_create(&ModelLabels {
                model: ModelLabel::SpeakrsCommunity1,
            })
            .set(error);
        let total = leased.0 + leased.1;
        if total > 0 && error.unsigned_abs() * 10 > total {
            tracing::warn!(
                error_bytes = error,
                leased_bytes = total,
                "the model took more or less VRAM than its lease: fix [models.speakrs-community1.vram]"
            );
        }
    }
}
