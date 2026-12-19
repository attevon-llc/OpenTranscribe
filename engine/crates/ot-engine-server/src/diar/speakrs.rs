//! Loading speakrs from the engine configuration into a running runner.
//!
//! The configuration has been checked for pending values before `serve` gets here, so a value
//! that is still pending is reported as the reason the models are not ready, not guessed.
//! CUDA modes open the card the process sees as ordinal 0 (one process per card; the container
//! or `CUDA_VISIBLE_DEVICES` picks the host card), with host card 0 refused, and lease the
//! model's VRAM from the ledger before loading.

#[cfg(not(feature = "diar-backend"))]
pub(crate) use none::load_from_config;

#[cfg(not(feature = "diar-backend"))]
mod none {
    use super::super::Wiring;
    use crate::routes::RouteCtx;

    /// Loads and starts speakrs for the registration.
    ///
    /// # Errors
    ///
    /// Always: this build has no backend.
    pub(crate) fn load_from_config(
        _ctx: &RouteCtx<'_>,
        _media: Option<std::sync::Arc<crate::ingest::audio::AudioIngest>>,
    ) -> Result<Wiring, String> {
        Err(
            "this build has no diarization backend: build ot-engine-server with the cpu \
             or a cuda feature"
                .into(),
        )
    }
}

#[cfg(feature = "diar-backend")]
pub(crate) use real::load_from_config;

#[cfg(feature = "diar-backend")]
mod real {
    use std::path::PathBuf;
    use std::sync::Arc;
    use std::time::{Duration, SystemTime};

    use ot_engine_config::{
        EngineConfig, MathMode, Residency as CfgResidency, SpeakrsConfig, SpeakrsMode,
        WindowRule as CfgRule,
    };
    use ot_engine_core::metrics::{ModelLabel, ModelLabels};
    use ot_engine_diar::embed::WindowRule;
    use ot_engine_diar::lease_watch::{LeasePeak, LeasePeakSink, LeaseWatch};
    use ot_engine_diar::load::{self, LoadSpec, Math, Mode, StreamPriority};
    use ot_engine_diar::{Runner, RunnerConfig};
    use ot_engine_gpu::{Governor, ModelId, Residency, VramProbe};

    use super::super::{EmbedLimits, LIVE_MODEL_ID, MODEL_ID, ModelInfo, PipelineSizes, Wiring};
    use crate::cpu::CpuBudget;
    use crate::gpu_glue::CardLedger;
    use crate::ingest::Ingest;
    use crate::ingest::audio::AudioIngest;
    use crate::routes::RouteCtx;
    use ot_engine_diar::tune::TuneState;

    use crate::settings::need;

    const MIB: u64 = 1024 * 1024;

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
            stream_priority: StreamPriority::Default,
        })
    }

    fn runner_config(cfg: &EngineConfig, cpu: &CpuBudget) -> Result<RunnerConfig, String> {
        let m = &cfg.models.speakrs_community1;
        let k = "models.speakrs-community1";
        let cores = cpu.cores.get();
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
            live_reserve: Duration::from_millis(cfg.live.diar.tick_ms.into()),
            live_follow_up: ot_engine_diar::DEFAULT_LIVE_FOLLOW_UP,
        })
    }

    /// `runner` with a live runner over the live diarizer's own copy of the models
    /// ([`live_spec`]), or as it is when live diarization shares its copy.
    fn attach_live(
        runner: Runner,
        spec: &LoadSpec,
        runner_cfg: RunnerConfig,
        ctx: &RouteCtx<'_>,
        governor: Option<&dyn Governor>,
    ) -> Result<Runner, String> {
        let Some(live_spec) = live_spec(spec, &ctx.settings.config) else {
            return Ok(runner);
        };
        let (live_backend, _) = load::load(&live_spec, governor, None)
            .map_err(|e| format!("the live diarizer's models: {e}"))?;
        let live = Runner::spawn(
            live_backend,
            RunnerConfig {
                live_reserve: Duration::ZERO,
                live_follow_up: ot_engine_diar::DEFAULT_LIVE_FOLLOW_UP,
                ..runner_cfg
            },
            Arc::clone(ctx.metrics),
            ctx.readiness.fault_latch(),
            tokio::runtime::Handle::current(),
        )
        .map_err(|e| e.to_string())?;
        Ok(runner.with_live_runner(live))
    }

    /// The live diarizer's own copy of the models: on a CUDA card with `live.diar.workspace_mb`
    /// above zero, the same files and math again, leased as `speakrs-community1-live`. speakrs
    /// loads a copy on a CUDA stream of its own, so a live tick runs beside the batch unit on
    /// the card instead of waiting for it (a unit cannot be interrupted), and that stream has the
    /// card's greatest priority, so the block scheduler starts the tick's blocks ahead of the
    /// batch unit's pending ones (U22; the streaming model does the same, U21).
    fn live_spec(spec: &LoadSpec, cfg: &EngineConfig) -> Option<LoadSpec> {
        let workspace_mb = u64::from(cfg.live.diar.workspace_mb);
        (workspace_mb > 0 && !matches!(spec.mode, Mode::Cpu)).then(|| LoadSpec {
            model: ModelId::new(LIVE_MODEL_ID),
            workspace_bytes: workspace_mb * MIB,
            residency: Residency::Pinned,
            stream_priority: StreamPriority::Greatest,
            ..spec.clone()
        })
    }

    /// `load::load`, logging the one INFO line every model load logs.
    fn logged_load(
        spec: &LoadSpec,
        governor: Option<&dyn Governor>,
        probe: Option<&dyn VramProbe>,
    ) -> Result<
        (
            ot_engine_diar::speakrs_backend::SpeakrsBackend,
            load::LoadReport,
        ),
        String,
    > {
        let started = std::time::Instant::now();
        let (backend, report) = load::load(spec, governor, probe).map_err(|e| e.to_string())?;
        tracing::info!(
            model = %spec.model,
            lease_mib = (report.leased_bytes.0 + report.leased_bytes.1).div_ceil(1 << 20),
            took_ms = started.elapsed().as_millis(),
            "model loaded"
        );
        Ok((backend, report))
    }

    /// Loads and starts speakrs for the registration.
    ///
    /// # Errors
    ///
    /// The reason the models cannot be made ready.
    pub(crate) fn load_from_config(
        ctx: &RouteCtx<'_>,
        media: Option<Arc<AudioIngest>>,
    ) -> Result<Wiring, String> {
        let cfg = &ctx.settings.config;
        let m = &cfg.models.speakrs_community1;
        let spec = spec(m)?;
        let runner_cfg = runner_config(cfg, &ctx.settings.cpu)?;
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
            Some(CardLedger::open(cfg, ctx.metrics)?)
        };
        let governor: Option<&dyn Governor> = device_ledger
            .as_ref()
            .map(|c| &*c.governor as &dyn Governor);
        let probe: Option<&dyn VramProbe> =
            device_ledger.as_ref().map(|c| &*c.device as &dyn VramProbe);
        let (backend, report) = logged_load(&spec, governor, probe)?;
        let tune = TuneState::classify(spec.tune_file.is_some(), report.tune_file_active);
        tracing::info!(tune = tune.as_str(), tune_file = %m.tune_file, "speakrs tune file");
        if spec.tune_file.is_some() && !report.tune_file_active {
            tracing::warn!(
                tune_file = %m.tune_file,
                "SPEAKRS_CUDA_TUNE_FILE does not name the configured tune file; speakrs ignores it"
            );
        }
        // Read after the jobs, not after the load: the arenas have not grown yet at the load.
        let watched = device_ledger
            .as_ref()
            .zip(report.free_before_load)
            .map(|(c, free)| (Arc::clone(&c.device) as Arc<dyn VramProbe>, free));
        let backend = LeaseWatch::new(
            backend,
            watched,
            report.leased_bytes.0 + report.leased_bytes.1,
            Arc::new(LeaseGauge {
                metrics: Arc::clone(ctx.metrics),
            }),
        );
        // The ledger is shared: Whisper, Parakeet and the text encoders lease from it later.
        let backend = match &device_ledger {
            Some(c) => backend.excluding_other_leases(
                Arc::clone(&c.governor) as Arc<dyn Governor>,
                spec.model.clone(),
            ),
            None => backend,
        };
        let info = ModelInfo {
            caps: ot_engine_diar::DiarBackend::capabilities(&backend).clone(),
            models_dir: spec.dir.display().to_string(),
            verified_at: SystemTime::now(),
            tune,
        };
        // Before the runner starts, so a gender model that cannot load leaves nothing running.
        #[cfg(feature = "gender")]
        let gender = crate::diar::gender::load_from_config(cfg, ctx.cpu_pool, governor)?;
        #[cfg(not(feature = "gender"))]
        let gender = None;
        let runner = Runner::spawn(
            backend,
            runner_cfg.clone(),
            Arc::clone(ctx.metrics),
            ctx.readiness.fault_latch(),
            tokio::runtime::Handle::current(),
        )
        .map_err(|e| e.to_string())?;
        let runner = attach_live(runner, &spec, runner_cfg, ctx, governor)?;
        Ok(Wiring {
            card: device_ledger,
            runner: runner.handle(),
            owner: Some(runner),
            ingest: media.map(|m| m as Arc<dyn Ingest>),
            info,
            window_rule,
            embed,
            sizes,
            gender,
        })
    }

    /// Exports `ot_engine_vram_lease_error_bytes` at each new high-water mark of what the model
    /// took, and warns once a taking runs past its lease.
    struct LeaseGauge {
        metrics: Arc<ot_engine_core::metrics::EngineMetrics>,
    }

    impl LeasePeakSink for LeaseGauge {
        fn peak(&self, peak: LeasePeak) {
            self.metrics
                .vram_lease_error_bytes
                .get_or_create(&ModelLabels {
                    model: ModelLabel::SpeakrsCommunity1,
                })
                .set(peak.error_bytes());
            if peak.overruns() {
                tracing::warn!(
                    taken_bytes = peak.taken_bytes,
                    leased_bytes = peak.leased_bytes,
                    "the model took more VRAM than its lease (the card's free memory fell by more \
                     than leased, less other models' leases; other processes and unleased \
                     allocations included): raise [models.speakrs-community1.vram]"
                );
            }
        }
    }

    #[cfg(test)]
    mod tests {
        use ot_engine_config::{LoadInputs, MapEnv};

        use super::*;

        /// The live diarizer's copy runs on the greatest-priority stream; batch diarization and
        /// the voiceprints keep the default one.
        #[test]
        fn only_the_live_copy_asks_for_the_greatest_stream_priority() {
            let cfg = ot_engine_config::load(&LoadInputs {
                operator_file: None,
                env: &MapEnv::default(),
                gpu: None,
            })
            .unwrap()
            .config;
            let batch = LoadSpec {
                model: ModelId::new(MODEL_ID),
                dir: PathBuf::from("/models"),
                mode: Mode::Cuda,
                segmentation_math: Math::Fp32,
                embedding_math: Math::Tf32,
                graphs: true,
                tune_file: None,
                weights_bytes: MIB,
                workspace_bytes: MIB,
                residency: Residency::Pinned,
                stream_priority: StreamPriority::Default,
            };
            assert_eq!(batch.stream_priority, StreamPriority::Default);
            assert!(cfg.live.diar.workspace_mb > 0);
            let live = live_spec(&batch, &cfg).unwrap();
            assert_eq!(live.stream_priority, StreamPriority::Greatest);
            assert_eq!(live.model, ModelId::new(LIVE_MODEL_ID));
        }
    }
}
