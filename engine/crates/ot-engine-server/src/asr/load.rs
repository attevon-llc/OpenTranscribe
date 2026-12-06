//! Loading the native Whisper backend and its VAD from the engine configuration.
//!
//! `backend = "native"` runs the model on `ot-whisper` (`device = "cuda"`: the card the process
//! sees as ordinal 0, host card 0 refused by the card rules as for speakrs; `"cpu"`: the FP32
//! host reference). `backend = "ct2"` is not served: the CTranslate2 bridge is not built into
//! this engine. The model's VRAM lease under the governor and loading on first use are LN-C5's
//! (WN plan section 5.10); here the model loads at start.

#[cfg(not(all(feature = "native-whisper", feature = "vad-ort")))]
pub use none::load_from_config;

#[cfg(not(all(feature = "native-whisper", feature = "vad-ort")))]
mod none {
    use super::super::Recogniser;
    use crate::routes::RouteCtx;

    /// Loads the recogniser and names its model.
    ///
    /// # Errors
    ///
    /// Always: this build has no native Whisper backend.
    pub fn load_from_config(_ctx: &RouteCtx<'_>) -> Result<(Recogniser, String), String> {
        Err(
            "this build has no native Whisper backend: build ot-engine-server with the \
             native-whisper and vad-ort features (cuda-rtx30 and cuda have both)"
                .into(),
        )
    }
}

#[cfg(all(feature = "native-whisper", feature = "vad-ort"))]
pub use real::load_from_config;

#[cfg(all(feature = "native-whisper", feature = "vad-ort"))]
mod real {
    use std::path::PathBuf;
    use std::sync::Arc;

    use ot_engine_asr::Descriptors;
    use ot_engine_asr::whisper::native::{LaneSizes, NativeConfig, NativeDevice, NativeWhisper};
    use ot_engine_config::{AsrRuntime, EngineConfig, NativeDevice as CfgDevice};
    use ot_engine_gpu::batcher::BatcherConfig;
    use ot_engine_vad::silero::SileroOptions;

    use super::super::{ENGINE_ID, Recogniser, SileroFile, VadPool};
    use crate::card_rules::CardRules;
    use crate::routes::RouteCtx;

    /// VAD models kept loaded between jobs.
    const VAD_IDLE: usize = 4;

    fn device(cfg: &EngineConfig) -> Result<NativeDevice, String> {
        let n = &cfg.models.whisper_large_v3_turbo.native;
        match n.device {
            CfgDevice::Cpu => Ok(NativeDevice::Host),
            CfgDevice::Cuda => {
                CardRules::from_config(&cfg.gpu)
                    .map_err(|e| e.to_string())?
                    .resolve_system(0)
                    .map_err(|e| format!("the card cannot be selected: {e}"))?;
                Ok(NativeDevice::Cuda { graphs: n.graphs })
            }
        }
    }

    fn vad(cfg: &EngineConfig) -> Result<VadPool, String> {
        let source = SileroFile {
            model: PathBuf::from(&cfg.vad.model),
            opts: SileroOptions {
                ort_library: (!cfg.vad.ort_library.is_empty())
                    .then(|| PathBuf::from(&cfg.vad.ort_library)),
                intra_threads: 1,
            },
        };
        VadPool::new(Box::new(source), VAD_IDLE).map_err(|e| format!("vad.model: {e}"))
    }

    /// Loads the recogniser and names its model (`<engine id>@<revision>`).
    ///
    /// # Errors
    ///
    /// Why it cannot be served: another backend, a pending batcher value, a refused card, the
    /// VAD model or the Whisper weights not loading.
    pub fn load_from_config(ctx: &RouteCtx<'_>) -> Result<(Recogniser, String), String> {
        let cfg = &ctx.settings.config;
        let m = &cfg.models.whisper_large_v3_turbo;
        if m.backend != AsrRuntime::Native {
            return Err(
                "backend = \"ct2\": the CTranslate2 bridge is not built into this engine".into(),
            );
        }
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
        let device = device(cfg)?;
        let latch = ctx.readiness.fault_latch();
        let whisper = NativeWhisper::start(
            descriptor,
            &NativeConfig {
                dir: PathBuf::from(&m.native.dir),
                device,
                sizes,
                batcher,
            },
            Box::new(move |reason| {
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
        ))
    }
}
