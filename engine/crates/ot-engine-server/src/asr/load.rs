//! Loading the native Whisper backend and its VAD from the engine configuration.
//!
//! `backend = "native"` runs the model on `ot-whisper` (`device = "cuda"`: the card the process
//! sees as ordinal 0, host card 0 refused by the card rules as for speakrs; `"cpu"`: the native
//! CPU backend on a pool of the `[cpu]` budget's threads, lane CPU-W). A build with
//! `whisper-cpu` and without `native-whisper` (the CPU-only image) has no Whisper kernels and
//! refuses `"cuda"`. `backend = "ct2"` is not served: the CTranslate2 bridge is not built into
//! this engine. On CUDA the model is a model of the card's registry, like every other one
//! (plan `v080_whisper_loader_and_batch_invariance` section 6.2): `residency = "pinned"` loads it
//! at start, `"lazy"` on its first window, and the registry may evict it once idle. On the CPU it
//! loads at start and stays.

#[cfg(not(feature = "whisper-cpu"))]
pub use none::load_from_config;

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
    pub fn load_from_config(
        _ctx: &RouteCtx<'_>,
        _card: Option<CardLedger>,
    ) -> Result<(Recogniser, String, Option<CardLedger>), String> {
        Err(
            "this build has no native Whisper backend: build ot-engine-server with the \
             whisper-cpu feature (cpu, cuda-rtx30 and cuda have it)"
                .into(),
        )
    }
}

#[cfg(feature = "whisper-cpu")]
pub use real::load_from_config;

#[cfg(feature = "whisper-cpu")]
mod real {
    use std::path::PathBuf;
    use std::sync::Arc;

    use ot_engine_asr::Descriptors;
    use ot_engine_asr::whisper::native::{
        Budget, EngineObserver, LaneSizes, NativeConfig, NativeDevice, NativeResidence,
        NativeWhisper,
    };
    use ot_engine_config::{AsrRuntime, EngineConfig, NativeDevice as CfgDevice, NativeWeights};
    use ot_engine_core::Class;
    use ot_engine_core::metrics::ModelLabel;
    use ot_engine_gpu::batcher::BatcherConfig;
    use ot_engine_gpu::pcm::PcmArena;
    use ot_engine_gpu::registry::residency;
    use ot_whisper::manifest::{Manifest, WeightDtype};

    use super::super::{ENGINE_ID, Recogniser, SileroFile, VadPool};
    use crate::cpu::CpuBudget;
    use crate::gpu_glue::CardLedger;
    use crate::routes::RouteCtx;

    /// VAD models kept loaded between jobs.
    const VAD_IDLE: usize = 4;

    /// Refuses an export whose storage is not the configured `native.weights`: `"f16"` serves an
    /// FP16 (or the FP32 oracle) export, `"i8"` only an INT8 one, so a setting and a directory
    /// that disagree fail at load instead of running the other arithmetic.
    fn check_weights(weights: NativeWeights, dir: &str) -> Result<(), String> {
        let manifest = Manifest::load(std::path::Path::new(dir))
            .map_err(|e| format!("native.dir {dir}: {e}"))?;
        let fits = match weights {
            NativeWeights::F16 => manifest.dtype != WeightDtype::I8,
            NativeWeights::I8 => manifest.dtype == WeightDtype::I8,
        };
        if fits {
            Ok(())
        } else {
            Err(format!(
                "native.weights = {weights:?} but native.dir {dir} holds a {:?} export",
                manifest.dtype
            ))
        }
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
            CfgDevice::Cpu => Ok((cpu_device(&ctx.settings.cpu), card)),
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

    /// The CPU backend on every thread of the `[cpu]` budget.
    pub(super) fn cpu_device(budget: &CpuBudget) -> NativeDevice {
        NativeDevice::Cpu {
            threads: budget.cores,
        }
    }

    fn vad(cfg: &EngineConfig) -> Result<VadPool, String> {
        let source = SileroFile {
            model: PathBuf::from(&cfg.vad.model),
        };
        VadPool::new(Box::new(source), VAD_IDLE).map_err(|e| format!("vad.model: {e}"))
    }

    /// The DevicePcm arena of the CUDA lane: `gpu.pcm_arena_mb` of 30 s PCM pages, or none (the
    /// host lane, or 0 MB) and every window is featurised on the host.
    pub(super) fn pcm_arena(mb: u64, device: NativeDevice) -> Option<Arc<PcmArena>> {
        (mb > 0 && matches!(device, NativeDevice::Cuda { .. })).then(|| PcmArena::new(mb << 20))
    }

    /// Loads the recogniser and names its model (`<engine id>@<revision>`); on CUDA it leases
    /// from `card` (opened here when no registration before it did), which it returns.
    ///
    /// # Errors
    ///
    /// Why it cannot be served: another backend, a pending batcher or budget value, a refused
    /// card or lease, the VAD model or the Whisper weights not loading.
    pub fn load_from_config(
        ctx: &RouteCtx<'_>,
        card: Option<CardLedger>,
    ) -> Result<(Recogniser, String, Option<CardLedger>), String> {
        let cfg = &ctx.settings.config;
        let m = &cfg.models.whisper_large_v3_turbo;
        if m.backend != AsrRuntime::Native {
            return Err(
                "backend = \"ct2\": the CTranslate2 bridge is not built into this engine".into(),
            );
        }
        if m.native.weights == NativeWeights::I8 && !cfg!(feature = "int8-whisper") {
            return Err(
                "native.weights = \"i8\": this build has no INT8 Whisper encoder (feature \
                 int8-whisper, in the cuda-rtx30 and cuda images)"
                    .into(),
            );
        }
        check_weights(m.native.weights, &m.native.dir)?;
        let descriptor = Descriptors::embedded()
            .and_then(|d| d.by_engine_id(ENGINE_ID).cloned())
            .map_err(|e| e.to_string())?;
        let batcher =
            BatcherConfig::from_config(ENGINE_ID, &m.batching, cfg.admission.backfill_min_share)
                .map_err(|e| e.to_string())?;
        let width = |k: &str, v: u32| {
            usize::try_from(v).map_err(|_| format!("native.{k} = {v} does not fit in memory"))
        };
        let sizes = LaneSizes {
            groups: width("lane.groups", m.native.lane.groups)?,
            width: width("lane.width", m.native.lane.width)?,
            steps_per_check: width("steps_per_check", m.native.steps_per_check)?,
        };
        let vad = vad(cfg)?;
        let (device, card) = device(ctx, card)?;
        let budget = Budget {
            observer: Arc::new(EngineObserver::new(
                ModelLabel::WhisperLargeV3Turbo,
                Arc::clone(ctx.metrics),
            )),
            tune: (!m.native.tune_volume.is_empty()).then(|| PathBuf::from(&m.native.tune_volume)),
            pcm_arena: pcm_arena(cfg.gpu.pcm_arena_mb, device),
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
        let whisper = NativeWhisper::start(
            descriptor,
            &NativeConfig {
                dir: PathBuf::from(&m.native.dir),
                device,
                sizes,
                batcher,
                budget,
                residence,
            },
            Arc::new(move |reason| {
                latch.trip(format!("native Whisper: {reason}"));
            }),
        )
        .map_err(|e| format!("native.dir {}: {e}", m.native.dir))?;
        let model = format!("{ENGINE_ID}@{}", whisper.text().manifest().source.revision);
        let whisper = Arc::new(whisper);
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
    use std::num::NonZeroUsize;

    use ot_engine_asr::whisper::native::NativeDevice;

    use super::real::{cpu_device, pcm_arena};
    use crate::cpu::CpuBudget;

    #[test]
    fn the_cuda_lane_gets_an_arena_of_the_configured_size_and_the_host_lane_none() {
        let cuda = NativeDevice::Cuda { graphs: true };
        let arena = pcm_arena(512, cuda);
        assert_eq!(arena.map(|a| a.capacity_pages()), Some(559));
        assert!(pcm_arena(0, cuda).is_none());
        assert!(pcm_arena(512, NativeDevice::Host).is_none());
        assert!(pcm_arena(512, cpu_device(&budget(3))).is_none());
    }

    fn budget(cores: usize) -> CpuBudget {
        let config = ot_engine_config::CpuConfig {
            profile: ot_engine_config::CpuProfile::Desktop,
            server: ot_engine_config::CpuBudgetConfig {
                cores_share: 1.0,
                nice: 0,
                backfill_max_running: 0,
            },
            desktop: ot_engine_config::CpuBudgetConfig {
                cores_share: 0.5,
                nice: 10,
                backfill_max_running: 1,
            },
        };
        CpuBudget::from_config(&config, NonZeroUsize::MIN.saturating_add(cores * 2 - 1))
    }

    #[test]
    fn the_cpu_device_is_the_native_cpu_backend_on_the_budgets_threads() {
        assert_eq!(
            cpu_device(&budget(3)),
            NativeDevice::Cpu {
                threads: NonZeroUsize::new(3).unwrap()
            },
            "device = \"cpu\" serves the CPU backend, not the host reference"
        );
    }
}
