//! Whether the live slot counts were measured on this card, said where an operator looks: one WARN
//! when the engine starts and the `live` object of `/healthz`.
//!
//! A slot count that nobody measured on the card still serves, but it is a derivation: it can be
//! too high (sessions the card cannot keep up with) or too low (capacity left unused). The
//! command that replaces it with a measurement is `ot-engine-bench live-capacity`.

use ot_engine_config::{CapacitySource, EngineConfig, LiveConfig};
use serde_json::{Map, Value, json};

/// The WARN a provisional capacity earns, or `None` when no live slot is configured or the slots
/// were measured.
#[must_use]
pub(crate) fn warning(live: &LiveConfig, profile: &str) -> Option<String> {
    (live.enabled() && live.capacity_source == CapacitySource::Provisional).then(|| {
        let r = live.max_redecode_sessions;
        format!(
            "live capacity is provisional: max_streams {}, max_redecode_sessions parakeet {} and \
             whisper {} are derived, not measured on this card; run `ot-engine-bench live-capacity \
             --profile {profile}` once and keep the operator file it writes",
            live.max_streams, r.parakeet, r.whisper
        )
    })
}

/// Logs the WARN, if any, and adds the `live` object to the `/healthz` fields `health`: present
/// only when a live slot is configured.
pub(crate) fn announce(config: &EngineConfig, health: &mut Map<String, Value>) {
    let live = &config.live;
    if !live.enabled() {
        return;
    }
    if let Some(message) = warning(live, &config.gpu.profile) {
        tracing::warn!("{message}");
    }
    health.insert("live".to_owned(), live_object(config));
}

/// The `live` object: where the slot counts came from and, when the streaming engine can be
/// served, the id of its model at the default lookahead (the model the log says is registered; it
/// loads on a session's first audio, so this names it, it does not say it is resident).
pub(crate) fn live_object(config: &EngineConfig) -> Value {
    let live = &config.live;
    let mut object = json!({ "capacity_source": live.capacity_source.as_str() });
    if live.max_streams > 0
        && let Ok(streaming) = crate::live_stream::served(config)
    {
        object["streaming_model"] = json!(
            crate::live_stream::model_id(streaming.set.name(), streaming.lookahead).to_string()
        );
    }
    object
}

#[cfg(test)]
mod tests {
    use super::*;

    fn live(source: CapacitySource, parakeet: u32) -> LiveConfig {
        let mut config = ot_engine_config::load(&ot_engine_config::LoadInputs {
            operator_file: None,
            env: &ot_engine_config::MapEnv::default(),
            gpu: None,
        })
        .unwrap()
        .config;
        config.live.capacity_source = source;
        config.live.max_redecode_sessions.parakeet = parakeet;
        config.live
    }

    #[test]
    fn a_provisional_capacity_warns_and_names_the_command_that_measures_it() {
        let w = warning(&live(CapacitySource::Provisional, 2), "rtx3080ti-12g").unwrap();
        assert!(w.contains("parakeet 2"), "{w}");
        assert!(
            w.contains("ot-engine-bench live-capacity --profile rtx3080ti-12g"),
            "{w}"
        );
    }

    #[test]
    fn a_measured_capacity_and_a_card_without_live_slots_do_not_warn() {
        assert_eq!(warning(&live(CapacitySource::Measured, 2), "p"), None);
        assert_eq!(warning(&live(CapacitySource::Provisional, 0), "p"), None);
    }
}
