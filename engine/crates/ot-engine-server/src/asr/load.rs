//! Loading the native Whisper backend and its VAD from the engine configuration.
//!
//! `backend = "native"` runs the model on `ot-whisper` (`device = "cuda"`: the card the process
//! sees as ordinal 0, host card 0 refused by the card rules as for speakrs; `"cpu"`: the native
//! CPU backend on a pool of the `[cpu]` budget's threads). A build with
//! `whisper-cpu` and without `native-whisper` (the CPU-only image) has no Whisper kernels and
//! refuses `"cuda"`. On CUDA the model is a model of the card's registry, like every other one
//! (plan `v080_whisper_loader_and_batch_invariance` section 6.2): `residency = "pinned"` loads it
//! at start, `"lazy"` on its first window, and the registry may evict it once idle. On the CPU it
//! loads at start and stays.

#[cfg(not(feature = "whisper-cpu"))]
pub(crate) use none::load_from_config;

#[cfg(not(feature = "whisper-cpu"))]
mod none {
    use super::super::Recogniser;
    use crate::gpu_glue::CardLedger;
    use crate::routes::RouteCtx;

    /// Loads the recogniser and names its model.
    ///
    /// # Errors
    ///
    /// Always: this build has no native Whisper backend.
    pub(crate) fn load_from_config(
        _ctx: &RouteCtx<'_>,
        _card: Option<CardLedger>,
        _served: &crate::models::precision::StartedAt,
    ) -> Result<(Recogniser, String, Option<CardLedger>), String> {
        Err(
            "this build has no native Whisper backend: build ot-engine-server with the \
             whisper-cpu feature (cpu, cuda-rtx30 and cuda have it)"
                .into(),
        )
    }
}

#[cfg(feature = "whisper-cpu")]
pub(crate) use real::load_from_config;
#[cfg(feature = "whisper-cpu")]
pub(super) use real::{check_export, chosen_export, lane_sizes};

#[cfg(feature = "whisper-cpu")]
mod real {
    use std::path::{Path, PathBuf};
    use std::sync::Arc;

    use ot_cpu::Compute;
    use ot_engine_asr::whisper::native::{
        Budget, EngineObserver, LaneSizes, NativeConfig, NativeDevice, NativeResidence,
        NativeWhisper,
    };
    use ot_engine_config::{
        AsrRuntime, EngineConfig, NativeDevice as CfgDevice, NativeWeights, VadDevice,
        WhisperModelConfig,
    };
    use ot_engine_core::Class;
    use ot_engine_gpu::batcher::BatcherConfig;
    use ot_engine_gpu::pcm::PcmArena;
    use ot_engine_gpu::registry::residency;
    use ot_engine_gpu::{Governor, ModelId};
    use ot_engine_vad::silero::{DEVICE_LEASE_BYTES, SileroCuda};
    use ot_whisper::manifest::Manifest;

    use super::super::select::{Selected, model_name, select};
    use super::super::{Recogniser, SileroDevice, SileroFile, VadPool};
    use crate::cpu::VadThreads;
    use crate::gpu_glue::CardLedger;
    use crate::models::export::served_dir;
    use crate::models::precision::StartedAt;
    use crate::routes::RouteCtx;

    /// VAD models kept loaded between jobs.
    const VAD_IDLE: usize = 4;

    /// The governor's name for the VAD's device copy.
    const VAD_DEVICE_MODEL: &str = "silero-vad";

    /// Refuses an export that is not the model the slot serves, so a directory of another model
    /// fails at load instead of running under this model's name. `dir` is the directory
    /// [`served_dir`] chose for `native.weights`, which already refused a storage that disagrees.
    pub(crate) fn check_export(selected: &Selected, dir: &Path) -> Result<(), String> {
        let manifest =
            Manifest::load(dir).map_err(|e| format!("native.dir {}: {e}", dir.display()))?;
        if manifest.source.repository == selected.repository {
            Ok(())
        } else {
            Err(format!(
                "native.model = {:?} is exported from {}, but native.dir {} holds an export of {}",
                selected.descriptor.engine_id,
                selected.repository,
                dir.display(),
                manifest.source.repository
            ))
        }
    }

    /// The export served for `model` from the FP16 export `dir`, and its storage: the precision
    /// an administrator chose (`models::precision`), else `default`. A chosen precision this
    /// engine cannot serve (`int8` false) or whose export is gone falls back to `default` with a
    /// warning, so a record never stops a model from serving; the storage returned is the one
    /// served, which the installer reports ([`StartedAt`]).
    pub(crate) fn chosen_export(
        root: &Path,
        model: &str,
        dir: &Path,
        default: NativeWeights,
        int8: bool,
    ) -> Result<(PathBuf, NativeWeights), String> {
        let chosen = crate::models::precision::chosen(root, model).unwrap_or(default);
        let at = |weights| served_dir(dir, weights).map(|path| (path, weights));
        if chosen == default {
            return at(default);
        }
        let served = if chosen == NativeWeights::I8 && !int8 {
            Err("this engine has no INT8 Whisper encoder on its lane".to_owned())
        } else {
            at(chosen)
        };
        served.or_else(|reason| {
            tracing::warn!(%model, ?chosen, %reason, "the chosen precision cannot be served; serving the default");
            at(default)
        })
    }

    /// Where the model runs, and the card ledger it leases from on CUDA (the one another
    /// registration opened, or a new one).
    fn device(
        ctx: &RouteCtx<'_>,
        card: Option<CardLedger>,
    ) -> Result<(NativeDevice, Option<CardLedger>), String> {
        let cfg = &ctx.settings.config;
        let n = &cfg.models.whisper_large_v3_turbo.native;
        match n.device {
            CfgDevice::Cpu => Ok((cpu_device(ctx.cpu_pool), card)),
            CfgDevice::Cuda if !cfg!(feature = "native-whisper") => Err(
                "native.device = \"cuda\": this build has no Whisper CUDA kernels (the CPU-only \
                 image); set native.device = \"cpu\""
                    .into(),
            ),
            CfgDevice::Cuda => {
                let card = match card {
                    Some(c) => c,
                    None => CardLedger::open(cfg, ctx.metrics)?,
                };
                Ok((NativeDevice::Cuda { graphs: n.graphs }, Some(card)))
            }
        }
    }

    /// The decode lane of the Whisper slot, which its on-demand models share the shape of.
    pub(crate) fn lane_sizes(
        m: &WhisperModelConfig,
        decode_capture: bool,
    ) -> Result<LaneSizes, String> {
        let width = |k: &str, v: u32| {
            usize::try_from(v).map_err(|_| format!("native.{k} = {v} does not fit in memory"))
        };
        Ok(LaneSizes {
            groups: width("lane.groups", m.native.lane.groups)?,
            width: width("lane.width", m.native.lane.width)?,
            steps_per_check: width("steps_per_check", m.native.steps_per_check)?,
            decode_capture,
        })
    }

    /// The CPU backend on the engine's one CPU pool.
    pub(crate) fn cpu_device(pool: &Arc<Compute>) -> NativeDevice {
        NativeDevice::Cpu {
            compute: Arc::clone(pool),
        }
    }

    /// Silero from `[vad]`, scanning on the VAD's own pools (`crate::cpu::VadThreads`): their
    /// threads keep the niceness the process started with, so a loaded host or a niced budget
    /// does not starve the scan every transcription waits for. With `device` (from
    /// [`vad_device`]) batch scans run on the card and live sessions stay on those pools.
    pub(crate) fn vad_source(
        cfg: &EngineConfig,
        threads: &VadThreads,
        device: Option<SileroDevice>,
    ) -> SileroFile {
        SileroFile {
            model: PathBuf::from(&cfg.vad.model),
            compute: Arc::clone(&threads.encode),
            driver: Arc::clone(&threads.driver),
            device,
        }
    }

    /// The device copy `[vad] device` asks for, leased from the card's governor (the card opened
    /// here when no registration before it did), and the card ledger.
    ///
    /// # Errors
    ///
    /// `"cuda"` in a build without the VAD's CUDA kernels; the card, the lease or the device copy
    /// failing.
    pub(crate) fn vad_device(
        ctx: &RouteCtx<'_>,
        card: Option<CardLedger>,
    ) -> Result<(Option<SileroDevice>, Option<CardLedger>), String> {
        let cfg = &ctx.settings.config;
        match cfg.vad.device {
            VadDevice::Cpu => Ok((None, card)),
            VadDevice::Cuda if !cfg!(feature = "vad-device") => Err(vad_device_unbuilt()),
            VadDevice::Cuda => {
                let card = match card {
                    Some(c) => c,
                    None => CardLedger::open(cfg, ctx.metrics)?,
                };
                let lease = card
                    .governor
                    .lease_fixed(&ModelId::new(VAD_DEVICE_MODEL), DEVICE_LEASE_BYTES)
                    .map_err(|e| format!("vad.device = \"cuda\": {e}"))?;
                let model = SileroCuda::open(Path::new(&cfg.vad.model), 0)
                    .map_err(|e| format!("vad.device = \"cuda\": {e}"))?;
                tracing::info!("the VAD scans batch jobs on the card");
                Ok((
                    Some(SileroDevice {
                        model,
                        _lease: lease,
                    }),
                    Some(card),
                ))
            }
        }
    }

    /// Why `[vad] device = "cuda"` is refused by a build without the kernels.
    pub(crate) fn vad_device_unbuilt() -> String {
        "vad.device = \"cuda\": this build has no VAD CUDA kernels (the CPU-only image); set \
         vad.device = \"cpu\""
            .into()
    }

    fn vad(
        ctx: &RouteCtx<'_>,
        card: Option<CardLedger>,
    ) -> Result<(VadPool, Option<CardLedger>), String> {
        let (device, card) = vad_device(ctx, card)?;
        let pool = VadPool::new(
            Box::new(vad_source(&ctx.settings.config, ctx.vad_threads, device)),
            VAD_IDLE,
        )
        .map(|pool| pool.timed(Arc::clone(ctx.metrics)))
        .map_err(|e| format!("vad.model: {e}"))?;
        Ok((pool, card))
    }

    /// The DevicePcm arena of the CUDA lane: `gpu.pcm_arena_mb` of 30 s PCM pages, or none (the
    /// host lane, or 0 MB) and every window is featurised on the host.
    pub(super) fn pcm_arena(mb: u64, device: &NativeDevice) -> Option<Arc<PcmArena>> {
        (mb > 0 && matches!(device, NativeDevice::Cuda { .. })).then(|| PcmArena::new(mb << 20))
    }

    /// Loads the recogniser and names its model (`<engine id>@<revision>`, the model `native.model` names); on CUDA it leases
    /// from `card` (opened here when no registration before it did), which it returns.
    ///
    /// # Errors
    ///
    /// Why it cannot be served: another backend, a pending batcher or budget value, a refused
    /// card or lease, the VAD model or the Whisper weights not loading.
    pub(crate) fn load_from_config(
        ctx: &RouteCtx<'_>,
        card: Option<CardLedger>,
        served: &StartedAt,
    ) -> Result<(Recogniser, String, Option<CardLedger>), String> {
        let cfg = &ctx.settings.config;
        let m = &cfg.models.whisper_large_v3_turbo;
        if m.backend != AsrRuntime::Native {
            return Err("a Whisper model runs on backend = \"native\"".into());
        }
        if m.native.weights == NativeWeights::I8 && !cfg!(feature = "int8-whisper") {
            return Err(
                "native.weights = \"i8\": this build has no INT8 Whisper encoder (feature \
                 int8-whisper, in the cuda-rtx30 and cuda images)"
                    .into(),
            );
        }
        let selected = select(cfg)?;
        // The export the administrator's choice or `native.weights` picks: `dir`, or the INT8
        // export beside it.
        let int8 = cfg!(feature = "int8-whisper") && m.native.device == CfgDevice::Cuda;
        let (dir, weights) = chosen_export(
            Path::new(&cfg.text.models_dir),
            &m.native.model,
            Path::new(&m.native.dir),
            m.native.weights,
            int8,
        )?;
        check_export(&selected, &dir)?;
        let batcher = BatcherConfig::from_config(
            &selected.descriptor.engine_id,
            &m.batching,
            cfg.admission.backfill_min_share,
        )
        .map_err(|e| e.to_string())?;
        let sizes = lane_sizes(m, cfg.decode_capture())?;
        let (vad, card) = vad(ctx, card)?;
        let (device, card) = device(ctx, card)?;
        let budget = Budget {
            observer: Arc::new(EngineObserver::new(selected.label, Arc::clone(ctx.metrics))),
            tune: (!m.native.tune_volume.is_empty()).then(|| PathBuf::from(&m.native.tune_volume)),
            pcm_arena: pcm_arena(cfg.gpu.pcm_arena_mb, &device),
        };
        // Whisper serves the interactive and bulk paths: evicted after the backfill and bulk
        // models (the registry's eviction order by class).
        let residence = match &card {
            Some(c) => NativeResidence::Registry {
                registry: c.registry.clone(),
                residency: residency(m.residency),
                class: Class::Interactive,
            },
            None => NativeResidence::Fixed,
        };
        let latch = ctx.readiness.fault_latch();
        let descriptor = selected.descriptor;
        let whisper = NativeWhisper::start(
            descriptor.clone(),
            &NativeConfig {
                dir: dir.clone(),
                device: device.clone(),
                sizes,
                batcher,
                budget,
                residence,
            },
            Arc::new(move |reason| {
                latch.trip(format!("native Whisper: {reason}"));
            }),
        )
        .map_err(|e| format!("native.dir {}: {e}", dir.display()))?;
        let model = model_name(&descriptor, &whisper.text().manifest().source.revision);
        let whisper = Arc::new(whisper);
        served.note(&m.native.model, weights);
        tracing::info!(%model, ?device, "the native Whisper backend is ready");
        Ok((
            Recogniser::new(whisper.clone(), whisper, Arc::new(vad)),
            model,
            card,
        ))
    }
}

#[cfg(all(test, feature = "whisper-cpu"))]
mod tests {
    use std::sync::Arc;

    use ot_cpu::Compute;
    use ot_engine_asr::whisper::native::NativeDevice;

    use super::real::{check_export, cpu_device, pcm_arena, vad_device_unbuilt, vad_source};

    type Res<T = ()> = Result<T, Box<dyn std::error::Error>>;

    /// The synthetic Whisper of ot-whisper's fixtures, exported as if from `repository` at
    /// `revision` (what `models export-whisper` writes for a manifest set).
    fn export_of(repository: &str, revision: &str) -> Res<tempfile::TempDir> {
        let src = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../ot-whisper/tests/fixtures/synth/model");
        let dir = tempfile::tempdir()?;
        let options = ot_whisper::export::ExportOptions {
            dtype: ot_whisper::manifest::WeightDtype::F32,
            repository: Some(repository.into()),
            revision: Some(revision.into()),
            license: "NOASSERTION".into(),
        };
        ot_whisper::export::export_whisper(&src, dir.path(), &options)?;
        Ok(dir)
    }

    fn selected(class: &str) -> Res<super::super::select::Selected> {
        let cfg = ot_engine_config::load(&ot_engine_config::LoadInputs {
            operator_file: None,
            env: &ot_engine_config::MapEnv::new([
                ("OT_ENGINE__GPU__PROFILE", "rtx3080ti-12g"),
                ("OT_ENGINE__GPU__CLASSES", class),
            ]),
            gpu: None,
        })?
        .config;
        Ok(super::super::select::select(&cfg)?)
    }

    #[test]
    fn an_export_of_another_model_is_refused_instead_of_running_under_this_models_name() -> Res {
        let tiny = export_of(
            "openai/whisper-tiny",
            "169d4a4341b33bc18d8881c4b69c2e104e1cc0af",
        )?;
        let dir = tiny.path();
        check_export(&selected(r#"["light-tiny"]"#)?, dir)?;
        let err = check_export(&selected("[]")?, dir)
            .err()
            .ok_or("turbo accepted a tiny export")?;
        assert!(
            err.contains("openai/whisper-large-v3-turbo") && err.contains("openai/whisper-tiny"),
            "{err}"
        );
        let base = check_export(&selected(r#"["light-base"]"#)?, dir)
            .err()
            .ok_or("base accepted a tiny export")?;
        assert!(base.contains("native.model = \"whisper-base\""), "{base}");
        Ok(())
    }

    #[test]
    fn the_cuda_lane_gets_an_arena_of_the_configured_size_and_the_host_lane_none()
    -> Result<(), ot_cpu::CpuError> {
        let cuda = NativeDevice::Cuda { graphs: true };
        let arena = pcm_arena(512, &cuda);
        assert_eq!(arena.map(|a| a.capacity_pages()), Some(559));
        assert!(pcm_arena(0, &cuda).is_none());
        assert!(pcm_arena(512, &NativeDevice::Host).is_none());
        let pool = Arc::new(Compute::new(1)?);
        assert!(pcm_arena(512, &cpu_device(&pool)).is_none());
        Ok(())
    }

    #[test]
    fn the_cpu_device_is_the_native_cpu_backend_on_the_engines_pool() -> Result<(), ot_cpu::CpuError>
    {
        let pool = Arc::new(Compute::new(3)?);
        assert!(
            matches!(cpu_device(&pool), NativeDevice::Cpu { compute } if Arc::ptr_eq(&compute, &pool)),
            "device = \"cpu\" serves the CPU backend on the engine's pool, not the host reference \
             or a pool of its own"
        );
        Ok(())
    }

    #[test]
    fn the_vad_scans_on_its_own_pools() -> Result<(), Box<dyn std::error::Error>> {
        let empty = tempfile::NamedTempFile::new()?.into_temp_path();
        let cfg = ot_engine_config::check_file(&empty)?.config;
        let threads = crate::cpu::CpuBudget::for_this_host(&cfg.cpu).vad_threads()?;
        assert_eq!(
            cfg.vad.device,
            ot_engine_config::VadDevice::Cpu,
            "the CPU is the default"
        );
        let source = vad_source(&cfg, &threads, None);
        assert!(source.device.is_none());
        assert!(
            Arc::ptr_eq(&source.compute, &threads.encode),
            "the VAD encodes on its encoder pool"
        );
        assert!(
            Arc::ptr_eq(&source.driver, &threads.driver),
            "the VAD's recurrence runs on its driver pool"
        );
        assert_eq!(source.model, std::path::PathBuf::from(&cfg.vad.model));
        Ok(())
    }

    #[test]
    fn a_cuda_vad_names_the_setting_and_the_cpu_way_out() {
        let why = vad_device_unbuilt();
        assert!(why.contains("vad.device = \"cuda\"") && why.contains("vad.device = \"cpu\""));
        let cfg = ot_engine_config::load(&ot_engine_config::LoadInputs {
            operator_file: None,
            env: &ot_engine_config::MapEnv::new([("OT_ENGINE__VAD__DEVICE", "cuda")]),
            gpu: None,
        })
        .map(|loaded| loaded.config.vad.device);
        assert!(
            matches!(cfg, Ok(ot_engine_config::VadDevice::Cuda)),
            "the setting reads from the environment: {cfg:?}"
        );
    }

    /// Whisper, the text encoders and the gender classifier on the CPU, as their registrations
    /// build them from `RouteCtx::cpu_pool`: all on the one pool, of the budget's size.
    #[cfg(feature = "gender")]
    #[test]
    fn every_cpu_model_computes_on_the_one_pool_of_the_budget() -> Result<(), ot_cpu::CpuError> {
        use std::num::NonZeroUsize;

        use ot_engine_config::{CpuBudgetConfig, CpuConfig, CpuProfile, SpeakrsMode};
        use ot_engine_diar::gender_model::GenderDevice;

        use crate::cpu::CpuBudget;

        let share = |cores_share| CpuBudgetConfig {
            cores_share,
            nice: 0,
            backfill_max_running: 0,
        };
        let config = CpuConfig {
            profile: CpuProfile::Desktop,
            server: share(1.0),
            desktop: share(0.5),
        };
        let six = NonZeroUsize::MIN.saturating_add(5);
        let pool = CpuBudget::from_config(&config, six).pool()?;
        assert_eq!(pool.threads(), 3, "half of six cores");
        let whisper = cpu_device(&pool);
        let text = crate::text::cpu_placement(&pool);
        let gender = crate::diar::gender::device(SpeakrsMode::Cpu, &pool);
        assert!(matches!(whisper, NativeDevice::Cpu { compute } if Arc::ptr_eq(&compute, &pool)));
        assert!(Arc::ptr_eq(text.pool(), &pool));
        assert!(matches!(gender, GenderDevice::Cpu { compute } if Arc::ptr_eq(&compute, &pool)));
        Ok(())
    }
}
