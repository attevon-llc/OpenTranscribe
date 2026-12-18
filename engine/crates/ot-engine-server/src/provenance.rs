//! Whether the values a shipped profile or class set were measured, said where an operator looks:
//! one WARN per layer when the engine starts, and the `profile_values` and `classes` objects of
//! `/healthz` (`profile` there is the profile's name).
//!
//! A profile for a card the project has not measured (`engine/config/profiles/`, or the one derived
//! at start for a card no shipped profile names) derives its budget, decoder count and model rows
//! from the measured RTX 3080 Ti profile so the engine starts;
//! a class (`gpu.classes`, `engine/config/classes/`) that points the Whisper slot at a light model
//! brings a lane, a batcher and a VRAM lease nobody measured on that model. Each lists those keys
//! as `provisional` in `gpu.class_sources`, as a profile marks `live.capacity_source`. They still
//! serve, but they are derivations: a measurement on the card or model replaces them.
//!
//! A key the operator file or the environment sets is the operator's value, not the profile's:
//! a derived one leaves the `provisional` list, and every one, derived, measured or a key no
//! profile sets, is reported under `profile_values.operator` with the layer that set it, as
//! `config check` names it.

use std::collections::BTreeMap;

use ot_engine_config::{EngineConfig, ValueSource, class_text, profile_text};
use serde_json::{Map, Value, json};

use crate::settings::Settings;

/// The keys a layer's own text lists in `[gpu.class_sources]`.
fn listed(text: Option<&str>) -> Vec<String> {
    text.and_then(|t| t.parse::<toml::Table>().ok())
        .and_then(|t| t.get("gpu")?.get("class_sources")?.as_table().cloned())
        .map(|t| t.keys().cloned().collect())
        .unwrap_or_default()
}

/// What one layer (the profile, or the applied classes together) derived, in key order.
#[derive(Debug, Default, PartialEq, Eq)]
pub(crate) struct Derived<'a> {
    /// Keys whose derived value is in force.
    pub provisional: Vec<&'a str>,
    /// Keys the layer derives whose value the operator set instead, by the layer that set it.
    pub operator: BTreeMap<&'a str, &'a str>,
}

impl<'a> Derived<'a> {
    /// `provisional` while a derived value is in force, `operator` when the operator set every
    /// derived key, `measured` otherwise.
    fn values(&self) -> &'static str {
        if !self.provisional.is_empty() {
            "provisional"
        } else if !self.operator.is_empty() {
            "operator"
        } else {
            "measured"
        }
    }

    fn push(&mut self, key: &'a str, operator: &'a BTreeMap<String, String>) {
        match operator.get(key) {
            Some(layer) => {
                self.operator.insert(key, layer.as_str());
            }
            None => self.provisional.push(key),
        }
    }
}

/// What the applied classes and the profile derived. A key both list belongs to the class, the
/// layer applied later. A layer above them (an operator file) that sets a key `measured` takes it
/// off both; one that sets the key's value moves it to `operator` (`operator_values`, the
/// [`ot_engine_config::Loaded`] field).
#[must_use]
pub(crate) fn derived<'a>(
    config: &'a EngineConfig,
    operator_values: &'a BTreeMap<String, String>,
) -> (Derived<'a>, Derived<'a>) {
    let from_classes: Vec<String> = config
        .gpu
        .classes
        .iter()
        .flat_map(|c| listed(class_text(c)))
        .collect();
    let from_profile = listed(profile_text(&config.gpu.profile).as_deref());
    let (mut classes, mut profile) = (Derived::default(), Derived::default());
    for (key, source) in &config.gpu.class_sources {
        if *source != ValueSource::Provisional {
            continue;
        }
        if from_classes.contains(key) {
            classes.push(key, operator_values);
        } else if from_profile.contains(key) {
            profile.push(key, operator_values);
        }
    }
    (classes, profile)
}

/// The WARNs the provisional layers earn: the classes' and the profile's, each only when it has a
/// provisional key.
#[must_use]
pub(crate) fn warnings(
    config: &EngineConfig,
    operator_values: &BTreeMap<String, String>,
) -> Vec<String> {
    let (classes, profile) = derived(config, operator_values);
    let (classes, profile) = (classes.provisional, profile.provisional);
    let mut out = Vec::new();
    if !config.gpu.classes.is_empty() && !classes.is_empty() {
        out.push(format!(
            "gpu.classes {} sets values that are provisional, derived and not measured on this \
             model: {}; they serve, but the light-model measurement (S9) replaces them",
            config.gpu.classes.join(", "),
            classes.join(", ")
        ));
    }
    if !profile.is_empty() {
        out.push(format!(
            "gpu.profile {} sets values that are provisional, derived from the measured \
             rtx3080ti-12g profile and not measured on this card: {}; they serve, but a \
             measurement on the card replaces them",
            config.gpu.profile,
            profile.join(", ")
        ));
    }
    out
}

/// [`report`] for the engine's settings.
pub(crate) fn announce(settings: &Settings, health: &mut Map<String, Value>) {
    report(&settings.config, &settings.operator_values, health);
}

/// Every key the profile's own text sets, dotted.
fn profile_keys(profile: &str) -> Vec<String> {
    fn walk(table: &toml::Table, prefix: &str, out: &mut Vec<String>) {
        for (key, value) in table {
            let path = if prefix.is_empty() {
                key.clone()
            } else {
                format!("{prefix}.{key}")
            };
            match value.as_table() {
                Some(child) => walk(child, &path, out),
                None => out.push(path),
            }
        }
    }
    let mut out = Vec::new();
    if let Some(table) = profile_text(profile).and_then(|t| t.parse::<toml::Table>().ok()) {
        walk(&table, "", &mut out);
    }
    out
}

/// `profile_values.values`: `provisional` while a derived value is in force, `operator` when an
/// operator layer replaces a value the profile sets (measured or derived), `measured` otherwise.
fn profile_verdict(
    profile: &Derived<'_>,
    name: &str,
    operator_values: &BTreeMap<String, String>,
) -> &'static str {
    let replaced = || {
        profile_keys(name)
            .iter()
            .any(|key| operator_values.contains_key(key))
    };
    match profile.values() {
        "measured" if replaced() => "operator",
        verdict => verdict,
    }
}

/// Logs the WARNs and adds to the `/healthz` fields `health` the `profile_values` object (always)
/// and the `classes` object (only when a class is applied). `profile_values.operator` names every
/// key an operator layer sets, with the layer.
pub(crate) fn report(
    config: &EngineConfig,
    operator_values: &BTreeMap<String, String>,
    health: &mut Map<String, Value>,
) {
    for message in warnings(config, operator_values) {
        tracing::warn!("{message}");
    }
    let (classes, profile) = derived(config, operator_values);
    health.insert(
        "profile_values".to_owned(),
        json!({
            "values": profile_verdict(&profile, &config.gpu.profile, operator_values),
            "provisional": profile.provisional,
            "operator": operator_values,
        }),
    );
    if config.gpu.classes.is_empty() {
        return;
    }
    health.insert(
        "classes".to_owned(),
        json!({
            "applied": config.gpu.classes,
            "values": classes.values(),
            "provisional": classes.provisional,
            "operator": classes.operator,
        }),
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    const NONE: &BTreeMap<String, String> = &BTreeMap::new();

    fn loaded(profile: &str, classes: &str, operator: Option<&str>) -> ot_engine_config::Loaded {
        let file = operator.map(|text| {
            let mut f = tempfile::NamedTempFile::new().unwrap();
            std::io::Write::write_all(&mut f, text.as_bytes()).unwrap();
            f
        });
        ot_engine_config::load(&ot_engine_config::LoadInputs {
            operator_file: file.as_ref().map(tempfile::NamedTempFile::path),
            env: &ot_engine_config::MapEnv::new([
                ("OT_ENGINE__GPU__PROFILE", profile),
                ("OT_ENGINE__GPU__CLASSES", classes),
            ]),
            gpu: None,
        })
        .unwrap()
    }

    fn config(profile: &str, classes: &str) -> EngineConfig {
        loaded(profile, classes, None).config
    }

    fn warnings_of(config: &EngineConfig) -> Vec<String> {
        warnings(config, NONE)
    }

    fn health(config: &EngineConfig) -> Map<String, Value> {
        health_with(config, NONE)
    }

    fn health_with(
        config: &EngineConfig,
        operator: &BTreeMap<String, String>,
    ) -> Map<String, Value> {
        let mut h = Map::new();
        report(config, operator, &mut h);
        h
    }

    /// A key the operator file sets is the operator's value: `/healthz` names the file for it
    /// and no longer counts it as provisional, and the WARN no longer names it.
    #[test]
    fn a_key_the_operator_file_sets_is_reported_as_the_operator_s() {
        // Above the 15 966 MB the profile commits with Parakeet, Whisper and the streaming model
        // pinned (GS-R R6).
        let l = loaded("a6000-48g", "[]", Some("[gpu]\nvram_budget_mb = 17000\n"));
        let h = health_with(&l.config, &l.operator_values);
        let values = &h["profile_values"];
        let layer = values["operator"]["gpu.vram_budget_mb"].as_str().unwrap();
        assert!(layer.starts_with("operator file "), "{values}");
        let provisional = values["provisional"].as_array().unwrap();
        assert!(
            !provisional.contains(&json!("gpu.vram_budget_mb")),
            "{values}"
        );
        // the profile's other derived keys still serve as derived
        assert_eq!(values["values"], "provisional", "{values}");
        assert!(
            provisional.contains(&json!("decode.concurrency")),
            "{values}"
        );
        let w = warnings(&l.config, &l.operator_values);
        assert!(!w[0].contains("gpu.vram_budget_mb"), "{}", w[0]);
    }

    /// The environment is an operator layer too; with every derived key set by the operator,
    /// the profile's values are the operator's.
    #[test]
    fn every_derived_key_set_by_the_operator_reports_operator() {
        let l = loaded("a6000-48g", "[]", None);
        let all: BTreeMap<String, String> = derived(&l.config, NONE)
            .1
            .provisional
            .iter()
            .map(|k| ((*k).to_owned(), "environment".to_owned()))
            .collect();
        let h = health_with(&l.config, &all);
        assert_eq!(h["profile_values"]["values"], "operator");
        assert_eq!(h["profile_values"]["provisional"], json!([]));
        assert!(warnings(&l.config, &all).is_empty());
    }

    /// Every key an operator layer sets is reported with its layer, on any profile: the sweep
    /// file replaces 20 and more of the measured 3080 Ti profile's values, and `/healthz` names
    /// each of them instead of an empty `operator` and `values = measured`.
    #[test]
    fn every_key_the_operator_sets_is_reported_on_a_measured_profile() {
        let sweep = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../config/operator.sweep.toml");
        let text = std::fs::read_to_string(sweep).unwrap();
        let l = loaded("rtx3080ti-12g", "[]", Some(&text));
        let h = health_with(&l.config, &l.operator_values);
        let values = &h["profile_values"];
        let operator = values["operator"].as_object().unwrap();
        let from_file = operator
            .values()
            .filter(|layer| layer.as_str().unwrap().starts_with("operator file "))
            .count();
        assert!(from_file >= 20, "{values}");
        for key in [
            "gpu.vram_budget_mb",
            "gpu.headroom_mb",
            "models.parakeet-tdt-0_6b-v3.batching.max_batch",
            "models.speakrs-community1.vram.workspace_mb",
        ] {
            let layer = operator[key].as_str().unwrap_or_default();
            assert!(layer.starts_with("operator file "), "{key}: {values}");
        }
        assert_eq!(operator["gpu.profile"], "environment", "{values}");
        assert_eq!(values["values"], "operator", "{values}");
        assert_eq!(values["provisional"], json!([]));
    }

    /// An operator key the profile does not set leaves the profile's values measured, and is
    /// still reported.
    #[test]
    fn an_operator_key_outside_the_profile_is_reported_and_the_profile_stays_measured() {
        let l = loaded(
            "rtx3080ti-12g",
            "[]",
            Some("[live]\nallowed_origins = [\"https://example.org\"]\n"),
        );
        let h = health_with(&l.config, &l.operator_values);
        let values = &h["profile_values"];
        let layer = values["operator"]["live.allowed_origins"].as_str().unwrap();
        assert!(layer.starts_with("operator file "), "{values}");
        assert_eq!(values["values"], "measured", "{values}");
    }

    #[test]
    fn a_light_class_warns_once_and_names_its_provisional_keys() {
        let w = warnings_of(&config("rtx3080ti-12g", r#"["light-tiny"]"#));
        assert_eq!(w.len(), 1, "{w:?}");
        assert!(w[0].contains("light-tiny"), "{}", w[0]);
        assert!(
            w[0].contains("models.whisper-large-v3-turbo.native.lane.groups"),
            "{}",
            w[0]
        );
        assert!(
            w[0].contains("models.whisper-large-v3-turbo.vram.workspace_mb"),
            "{}",
            w[0]
        );
    }

    #[test]
    fn no_class_and_a_class_of_measured_values_do_not_warn() {
        assert!(warnings_of(&config("rtx3080ti-12g", "[]")).is_empty());
        let mut measured = config("rtx3080ti-12g", r#"["light-tiny"]"#);
        for source in measured.gpu.class_sources.values_mut() {
            *source = ValueSource::Measured;
        }
        assert!(warnings_of(&measured).is_empty());
    }

    #[test]
    fn a_derived_profile_warns_and_healthz_says_provisional() {
        let c = config("a6000-48g", "[]");
        let w = warnings_of(&c);
        assert_eq!(w.len(), 1, "{w:?}");
        assert!(w[0].contains("gpu.profile a6000-48g"), "{}", w[0]);
        assert!(w[0].contains("gpu.vram_budget_mb"), "{}", w[0]);
        let h = health(&c);
        assert_eq!(h["profile_values"]["values"], "provisional");
        assert!(
            h["profile_values"]["provisional"]
                .as_array()
                .unwrap()
                .contains(&json!("decode.concurrency"))
        );
        assert!(h.get("classes").is_none());
    }

    /// A card no shipped profile names starts on a derived profile, which warns and reports
    /// provisional like a shipped derived one.
    #[test]
    fn a_profile_derived_at_start_warns_and_healthz_says_provisional() {
        let c = config("derived-sm89-24564mib-128sm", "[]");
        let w = warnings_of(&c);
        assert_eq!(w.len(), 1, "{w:?}");
        assert!(
            w[0].contains("gpu.profile derived-sm89-24564mib-128sm"),
            "{}",
            w[0]
        );
        assert!(w[0].contains("gpu.vram_budget_mb"), "{}", w[0]);
        assert_eq!(health(&c)["profile_values"]["values"], "provisional");
    }

    #[test]
    fn the_measured_profile_reports_measured() {
        let h = health(&config("rtx3080ti-12g", "[]"));
        assert_eq!(h["profile_values"]["values"], "measured");
        assert_eq!(h["profile_values"]["provisional"], json!([]));
    }

    #[test]
    fn a_key_a_class_and_the_profile_both_derive_is_the_class_s() {
        let c = config("a6000-48g", r#"["light-tiny"]"#);
        let h = health(&c);
        let key = json!("models.whisper-large-v3-turbo.vram.workspace_mb");
        let classes = h["classes"]["provisional"].as_array().unwrap();
        let profile = h["profile_values"]["provisional"].as_array().unwrap();
        assert!(classes.contains(&key));
        assert!(!profile.contains(&key));
        assert!(profile.contains(&json!("gpu.vram_budget_mb")));
        assert_eq!(warnings_of(&c).len(), 2);
    }
}
