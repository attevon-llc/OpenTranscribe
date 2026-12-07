//! Loading the Parakeet models of the configuration next to Whisper.
//!
//! Each model is registered with the card's model registry (the weights load on the first slice,
//! under the VRAM governor, and are evicted for another model when the card is short). A model
//! whose files are not provisioned, or whose values are still pending, is left out and reported;
//! the engine then serves Parakeet with the others, or not at all, and Whisper unchanged.

use ot_engine_config::EngineConfig;

use super::ParakeetModel;

/// The models that loaded, the default first, and why each of the others did not.
#[derive(Debug, Default)]
pub(super) struct Loaded {
    /// Loaded models.
    pub(super) models: Vec<ParakeetModel>,
    /// One line per model left out.
    pub(super) skipped: Vec<String>,
}

#[cfg(not(feature = "parakeet"))]
pub(super) fn load(_cfg: &EngineConfig, _card: &crate::gpu_glue::CardLedger) -> Loaded {
    Loaded {
        models: Vec::new(),
        skipped: vec![
            "this build has no Parakeet backend: build ot-engine-server with the parakeet \
             feature (cuda-rtx30 and cuda have it)"
                .into(),
        ],
    }
}

#[cfg(feature = "parakeet")]
pub(super) use real::load;

#[cfg(feature = "parakeet")]
mod real {
    use std::path::{Path, PathBuf};
    use std::sync::Arc;

    use ot_engine_asr::Descriptors;
    use ot_engine_asr::parakeet::ParakeetBackend;
    use ot_engine_asr::parakeet::scriptrs_glue::{ScriptrsFactory, Version};
    use ot_engine_gpu::registry::residency;

    use super::{EngineConfig, Loaded};
    use crate::asr::{ParakeetModel, Served};
    use crate::gpu_glue::CardLedger;
    use crate::parakeet::{MODELS, model_table, parakeet_config};

    /// `Provenance.asr_provider` of a model on scriptrs: `ot-engine/<runtime>`.
    const PROVIDER: &str = "ot-engine/scriptrs";

    /// The files scriptrs reads are provisioned in `dir`: the weights and a vocabulary.
    fn provisioned(dir: &Path, vocab: &str) -> Result<(), String> {
        for name in ["model.safetensors", vocab] {
            if !dir.join(name).is_file() {
                return Err(format!(
                    "{} is not provisioned (`ot-engine models pull`)",
                    dir.join(name).display()
                ));
            }
        }
        Ok(())
    }

    fn load_one(cfg: &EngineConfig, card: &CardLedger, id: &str) -> Result<ParakeetModel, String> {
        let table = model_table(cfg, id)?;
        let version =
            Version::from_engine_id(id).ok_or_else(|| format!("{id} has no checkpoint"))?;
        let stage: PathBuf = Path::new(&cfg.scratch.root).join("parakeet").join(id);
        let config = parakeet_config(cfg, id, stage)?;
        provisioned(&config.model_dir, &version.vocab_file())?;
        let descriptor = Descriptors::embedded()
            .and_then(|d| d.by_engine_id(id).cloned())
            .map_err(|e| e.to_string())?;
        let revision = config
            .model_dir
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or_else(|| format!("scriptrs.dir {} names no revision", table.scriptrs.dir))?
            .to_owned();
        let factory = Arc::new(ScriptrsFactory::new(version, config.clone()));
        let backend = ParakeetBackend::start(
            descriptor,
            config,
            card.registry.clone(),
            residency(table.residency),
            factory,
        )
        .map_err(|e| e.to_string())?;
        tracing::info!(model = id, %revision, "the Parakeet backend is ready");
        Ok(ParakeetModel::new(
            Arc::new(backend),
            Served {
                provider: PROVIDER.to_owned(),
                model: format!("{id}@{revision}"),
            },
        ))
    }

    /// Loads every Parakeet model the configuration and the card allow.
    pub(in crate::asr) fn load(cfg: &EngineConfig, card: &CardLedger) -> Loaded {
        let mut loaded = Loaded::default();
        for id in MODELS {
            match load_one(cfg, card, id) {
                Ok(model) => loaded.models.push(model),
                Err(reason) => loaded.skipped.push(format!("{id}: {reason}")),
            }
        }
        loaded
    }
}
