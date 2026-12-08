//! Serving a model set installed from the admin surface without a restart
//! (`models::install::Activate`).
//!
//! The recogniser's Parakeet and on-demand Whisper models are append-only lists
//! ([`super::hot_list::HotList`]). After an install verifies a set, the hook that serves it starts
//! the model the way the registration does at start (`load_parakeet::load_one`,
//! `load_on_demand::start`): registered lazily with the card's model registry, so its weights load
//! on its first job under the VRAM budget, evicting idle models for the room or refusing the job
//! with `device_bytes`, and the registry evicts it once idle. The hooks exist only on the card: the
//! CPU backend serves the slot's model alone. A live streaming set has no hook: its slots and the
//! live engine kinds are fixed when the live route mounts, so it is served from the next start.

#[cfg(any(feature = "parakeet", feature = "whisper-cpu"))]
use std::sync::Arc;

#[cfg(any(feature = "parakeet", feature = "whisper-cpu"))]
use crate::gpu_glue::CardLedger;
#[cfg(any(feature = "parakeet", feature = "whisper-cpu"))]
use crate::models::install::Activate;
use crate::routes::{Components, RouteCtx};

use super::Recogniser;

/// Adds the hooks that serve a newly installed Parakeet or on-demand Whisper set to `components`.
pub(super) fn register(recogniser: &Recogniser, ctx: &RouteCtx<'_>, components: &mut Components) {
    let Some(card) = components.card.clone() else {
        return;
    };
    #[cfg(feature = "parakeet")]
    components.activators.push(Arc::new(parakeet::Hook {
        config: Arc::new(ctx.settings.config.clone()),
        metrics: Arc::clone(ctx.metrics),
        card: card.clone(),
        models: recogniser.parakeet_models(),
    }));
    #[cfg(feature = "whisper-cpu")]
    if ctx
        .settings
        .config
        .models
        .whisper_large_v3_turbo
        .native
        .device
        == ot_engine_config::NativeDevice::Cuda
    {
        components.activators.push(Arc::new(whisper::Hook {
            deps: super::load_on_demand::StartDeps::of(ctx),
            card,
            models: recogniser.on_demand_models(),
        }));
    }
    #[cfg(not(any(feature = "parakeet", feature = "whisper-cpu")))]
    let _ = (recogniser, ctx, card);
}

#[cfg(feature = "parakeet")]
mod parakeet {
    use super::{Activate, Arc, CardLedger};
    use crate::asr::ParakeetModel;
    use crate::asr::hot_list::HotList;

    pub(super) struct Hook {
        pub(super) config: Arc<ot_engine_config::EngineConfig>,
        pub(super) metrics: Arc<ot_engine_core::metrics::EngineMetrics>,
        pub(super) card: CardLedger,
        pub(super) models: Arc<HotList<ParakeetModel>>,
    }

    impl Activate for Hook {
        fn activate(&self, set: &str) -> Result<Option<String>, String> {
            if !crate::parakeet::models(&self.config).contains(&set) {
                return Ok(None);
            }
            if self.models.position(|m| m.engine_id() == set).is_none() {
                let model = crate::asr::load_parakeet::load_one(
                    &self.config,
                    &self.card,
                    set,
                    &self.metrics,
                )?;
                self.models.push_unless(model, |m| m.engine_id() == set);
            }
            Ok(Some(set.to_owned()))
        }
    }
}

#[cfg(feature = "whisper-cpu")]
mod whisper {
    use std::path::Path;

    use super::{Activate, Arc, CardLedger};
    use crate::asr::WhisperModel;
    use crate::asr::hot_list::HotList;
    use crate::asr::load_on_demand::{StartDeps, start};

    pub(super) struct Hook {
        pub(super) deps: StartDeps,
        pub(super) card: CardLedger,
        pub(super) models: Arc<HotList<WhisperModel>>,
    }

    /// The model a `<model>-native` set holds, or `None` for any other set.
    pub(super) fn native_model(set: &str) -> Option<&str> {
        set.strip_suffix("-native")
    }

    impl Activate for Hook {
        fn activate(&self, set: &str) -> Result<Option<String>, String> {
            let Some(id) = native_model(set) else {
                return Ok(None);
            };
            let native = &self.deps.config.models.whisper_large_v3_turbo.native;
            // The slot's own model is served by the slot, started with the engine.
            let Some(dir) = native.on_demand.get(id).filter(|_| id != native.model) else {
                return Ok(None);
            };
            if self.models.position(|m| m.engine_id() == id).is_none() {
                let model = start(&self.deps, &self.card, id, Path::new(dir))?;
                self.models.push_unless(model, |m| m.engine_id() == id);
            }
            Ok(Some(id.to_owned()))
        }
    }
}

#[cfg(all(test, feature = "whisper-cpu"))]
mod tests {
    use super::whisper::native_model;

    #[test]
    fn only_a_native_set_names_a_whisper_model() {
        assert_eq!(
            native_model("whisper-tiny.en-native"),
            Some("whisper-tiny.en")
        );
        assert_eq!(native_model("parakeet-tdt-ctc-110m"), None);
    }
}
