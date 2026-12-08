//! Which Whisper model the engine's one Whisper slot serves.
//!
//! The slot's table is `models.whisper-large-v3-turbo` whatever the model, so operator files keep
//! working; `native.model` names the model, and the model descriptors decide everything the engine
//! says about it: the id provenance, `/healthz`, the metrics label and the card's registry use,
//! its languages, tasks and licence, and which provisioned set its export comes from.

use ot_engine_asr::{Descriptors, Family, ModelDescriptor};
use ot_engine_config::EngineConfig;
use ot_engine_core::metrics::ModelLabel;

use crate::models::export::native_set;
use crate::models::manifest::Manifest;

/// The model the Whisper slot serves.
#[derive(Debug, Clone)]
pub(super) struct Selected {
    /// Its descriptor.
    pub descriptor: ModelDescriptor,
    /// Its `model` metrics label.
    pub label: ModelLabel,
    /// The Hub repository of the set its export is made from (`<id>-native` in the manifest): an
    /// export of another repository is not this model.
    pub repository: String,
}

/// Looks the slot's `native.model` up.
///
/// # Errors
///
/// Why the id cannot be served: no descriptor, not a Whisper model, no metrics label, or no
/// provisioned native set to export it from.
pub(super) fn select(cfg: &EngineConfig) -> Result<Selected, String> {
    select_id(cfg.models.whisper_large_v3_turbo.native.model.as_str())
        .map_err(|e| format!("native.model {e}"))
}

/// Looks the Whisper model `id` (an engine id) up, for the slot or as an on-demand model.
///
/// # Errors
///
/// As [`select`], the message starting with the quoted id.
pub(super) fn select_id(id: &str) -> Result<Selected, String> {
    let descriptor = Descriptors::embedded()
        .and_then(|d| d.by_engine_id(id).cloned())
        .map_err(|e| format!("{id:?}: {e}"))?;
    if descriptor.family != Family::Whisper {
        return Err(format!("{id:?} is not a Whisper model"));
    }
    let label = ModelLabel::from_id(id)
        .ok_or_else(|| format!("{id:?}: the engine has no native runtime for it"))?;
    let set = native_set(id);
    let repository = Manifest::embedded()
        .and_then(|m| m.set(&set).map(|s| s.repository.clone()))
        .map_err(|e| format!("{id:?}: {e}"))?;
    Ok(Selected {
        descriptor,
        label,
        repository,
    })
}

/// `Provenance.asr_model` and the `asr_model` of `/healthz`: `<engine id>@<revision of the weights>`.
pub(super) fn model_name(descriptor: &ModelDescriptor, revision: &str) -> String {
    format!("{}@{revision}", descriptor.engine_id)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config(class: Option<&str>) -> EngineConfig {
        let classes = class.map_or_else(|| "[]".to_owned(), |c| format!("[\"{c}\"]"));
        ot_engine_config::load(&ot_engine_config::LoadInputs {
            operator_file: None,
            env: &ot_engine_config::MapEnv::new([
                ("OT_ENGINE__GPU__PROFILE", "rtx3080ti-12g"),
                ("OT_ENGINE__GPU__CLASSES", classes.as_str()),
            ]),
            gpu: None,
        })
        .unwrap()
        .config
    }

    #[test]
    fn the_default_configuration_serves_turbo() {
        let s = select(&config(None)).unwrap();
        assert_eq!(s.descriptor.engine_id, "whisper-large-v3-turbo");
        assert_eq!(s.label, ModelLabel::WhisperLargeV3Turbo);
        assert_eq!(s.repository, "openai/whisper-large-v3-turbo");
    }

    #[test]
    fn a_light_class_serves_its_model_under_its_own_id_and_label() {
        let tiny = select(&config(Some("light-tiny"))).unwrap();
        assert_eq!(tiny.descriptor.engine_id, "whisper-tiny");
        assert_eq!(tiny.label.as_str(), "whisper-tiny");
        assert_eq!(tiny.repository, "openai/whisper-tiny");
        let english = select(&config(Some("light-small-en"))).unwrap();
        assert_eq!(english.descriptor.engine_id, "whisper-small.en");
        assert!(
            english.descriptor.english_only,
            "the descriptor is the English-only model's, not turbo's"
        );
        let revision = Manifest::embedded()
            .unwrap()
            .set("whisper-tiny-native")
            .unwrap()
            .revision
            .clone();
        assert_eq!(
            model_name(&tiny.descriptor, &revision),
            format!("whisper-tiny@{revision}"),
            "provenance names the real model and the revision of its weights"
        );
    }

    #[test]
    fn every_light_class_serves_its_model() {
        for class in [
            "light-tiny-en",
            "light-base",
            "light-base-en",
            "light-small",
            "light-distil-large-v3",
        ] {
            select(&config(Some(class))).unwrap_or_else(|e| panic!("{class}: {e}"));
        }
    }

    #[test]
    fn a_model_that_is_not_whisper_is_refused() {
        let mut cfg = config(None);
        cfg.models.whisper_large_v3_turbo.native.model = "parakeet-tdt-0_6b-v3".into();
        let err = select(&cfg).unwrap_err();
        assert!(err.contains("not a Whisper model"), "{err}");
    }
}
