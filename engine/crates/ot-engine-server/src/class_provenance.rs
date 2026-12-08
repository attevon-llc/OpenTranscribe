//! Whether the values a shipped class set were measured, said where an operator looks: one WARN
//! when the engine starts and the `classes` object of `/healthz`.
//!
//! A class (`gpu.classes`, `engine/config/classes/`) that points the Whisper slot at a light model
//! brings a lane, a batcher and a VRAM lease nobody measured on that model; each class lists those
//! keys as `provisional` in `gpu.class_sources`, as a profile marks `live.capacity_source`. They
//! still serve, but they are derivations: the light-model measurement replaces them.

use ot_engine_config::{EngineConfig, ValueSource};
use serde_json::{Map, Value, json};

/// The key paths of the applied classes that are still provisional, in key order.
fn provisional_keys(config: &EngineConfig) -> Vec<&str> {
    config
        .gpu
        .class_sources
        .iter()
        .filter(|(_, source)| **source == ValueSource::Provisional)
        .map(|(key, _)| key.as_str())
        .collect()
}

/// The WARN a provisional class earns, or `None` when no class is applied or every value it sets
/// was measured.
#[must_use]
pub fn warning(config: &EngineConfig) -> Option<String> {
    let keys = provisional_keys(config);
    (!config.gpu.classes.is_empty() && !keys.is_empty()).then(|| {
        format!(
            "gpu.classes {} sets values that are provisional, derived and not measured on this \
             model: {}; they serve, but the light-model measurement (S9) replaces them",
            config.gpu.classes.join(", "),
            keys.join(", ")
        )
    })
}

/// Logs the WARN, if any, and adds the `classes` object to the `/healthz` fields `health`: present
/// only when a class is applied.
pub fn announce(config: &EngineConfig, health: &mut Map<String, Value>) {
    if config.gpu.classes.is_empty() {
        return;
    }
    if let Some(message) = warning(config) {
        tracing::warn!("{message}");
    }
    let keys = provisional_keys(config);
    health.insert(
        "classes".to_owned(),
        json!({
            "applied": config.gpu.classes,
            "values": if keys.is_empty() { "measured" } else { "provisional" },
            "provisional": keys,
        }),
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config(classes: &str) -> EngineConfig {
        ot_engine_config::load(&ot_engine_config::LoadInputs {
            operator_file: None,
            env: &ot_engine_config::MapEnv::new([
                ("OT_ENGINE__GPU__PROFILE", "rtx3080ti-12g"),
                ("OT_ENGINE__GPU__CLASSES", classes),
            ]),
            gpu: None,
        })
        .unwrap()
        .config
    }

    #[test]
    fn a_light_class_warns_once_and_names_its_provisional_keys() {
        let w = warning(&config(r#"["light-tiny"]"#)).unwrap();
        assert!(w.contains("light-tiny"), "{w}");
        assert!(
            w.contains("models.whisper-large-v3-turbo.native.lane.groups"),
            "{w}"
        );
        assert!(
            w.contains("models.whisper-large-v3-turbo.vram.workspace_mb"),
            "{w}"
        );
    }

    #[test]
    fn no_class_and_a_class_of_measured_values_do_not_warn() {
        assert_eq!(warning(&config("[]")), None);
        let mut measured = config(r#"["light-tiny"]"#);
        for source in measured.gpu.class_sources.values_mut() {
            *source = ValueSource::Measured;
        }
        assert_eq!(warning(&measured), None);
    }
}
