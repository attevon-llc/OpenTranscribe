//! What the loaded models report: the `/healthz` fields of the v0.7.0 sidecar client, the engine's
//! own fields, and the `Provenance` of results.

use std::time::{SystemTime, UNIX_EPOCH};

use ot_engine_config::EngineConfig;
use ot_engine_diar::DiarCapabilities;
use ot_engine_diar::embed::WindowRule;
use ot_engine_diar::tune::TuneState;
use ot_engine_proto::v1 as pb;
use serde_json::{Map, Value, json};

use super::PROVIDER;

/// The speakrs crate version the engine is built against; a test checks it against the pin in
/// `engine/Cargo.toml`.
pub(super) const SPEAKRS_VERSION: &str = "0.8.1";
/// The cudakit crate version the engine is built against (pinned the same way).
pub(super) const CUDAKIT_VERSION: &str = "0.3.0";

/// The loaded models, as `/healthz` and provenance describe them.
#[derive(Debug, Clone)]
pub struct ModelInfo {
    /// What is loaded.
    pub caps: DiarCapabilities,
    /// The model directory.
    pub models_dir: String,
    /// When the smoke run passed.
    pub verified_at: SystemTime,
    /// Whether speakrs reads a tune file (`diar.tune` in `/healthz`).
    pub tune: TuneState,
}

impl ModelInfo {
    /// The device the models run on: `cuda` or `cpu`.
    #[must_use]
    pub(crate) fn device(&self) -> &'static str {
        if self.caps.mode.starts_with("cuda") {
            "cuda"
        } else {
            "cpu"
        }
    }

    /// The fields of `/healthz`: those of the v0.7.0 sidecar client (`devices`, `models_*`) and the
    /// engine's own. `gender` is whether a gender model is loaded.
    #[must_use]
    pub(crate) fn health_fields(&self, cfg: &EngineConfig, gender: bool) -> Map<String, Value> {
        let device = self.device();
        let mut fields = common_fields(cfg);
        fields.extend([
            ("default_device".into(), json!(device)),
            ("devices".into(), json!([device])),
            ("supported_devices".into(), json!([device])),
            ("models_verified".into(), json!(true)),
            ("models_state".into(), json!("verified")),
            ("models_reason".into(), Value::Null),
            ("models_dir".into(), json!(self.models_dir)),
            ("models_set".into(), json!(super::MODEL_ID)),
            (
                "models_pipeline_revision".into(),
                json!(self.caps.model_revision),
            ),
            ("models_smoke_at".into(), json!(rfc3339(self.verified_at))),
            ("models_gender".into(), json!(gender)),
            ("diar".into(), json!({"tune": self.tune.as_str()})),
            (
                "math".into(),
                json!({
                    "segmentation": self.caps.segmentation_math,
                    "embedding": self.caps.embedding_math,
                }),
            ),
        ]);
        fields
    }
}

/// The fields of a `/healthz` whose models are not ready: the state and the reason, so the
/// client's readiness probe says why.
#[must_use]
pub(super) fn unverified_fields(reason: &str, cfg: &EngineConfig) -> Map<String, Value> {
    let mut fields = common_fields(cfg);
    fields.extend([
        ("devices".into(), json!([])),
        ("supported_devices".into(), json!([])),
        ("models_verified".into(), json!(false)),
        ("models_state".into(), json!("unverified")),
        ("models_reason".into(), json!(reason)),
        (
            "models_dir".into(),
            json!(cfg.models.speakrs_community1.dir),
        ),
        ("models_set".into(), json!(super::MODEL_ID)),
        ("models_gender".into(), json!(false)),
    ]);
    fields
}

fn common_fields(cfg: &EngineConfig) -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("engine".into(), json!("ot-engine"));
    m.insert(
        "crates".into(),
        json!({"speakrs": SPEAKRS_VERSION, "cudakit": CUDAKIT_VERSION}),
    );
    m.insert("kernel_tier".into(), json!(cfg.gpu.kernel_tier.as_str()));
    m
}

/// The spelling of a window rule in the config and in provenance.
#[must_use]
pub(super) const fn rule_name(rule: WindowRule) -> &'static str {
    match rule {
        WindowRule::TileTo10s => "tile_to_10s",
        WindowRule::NativeLength => "native_length",
    }
}

/// What produced a result.
#[must_use]
pub(super) fn provenance(info: &ModelInfo, rule: WindowRule, cfg: &EngineConfig) -> pb::Provenance {
    pb::Provenance {
        diarization_provider: PROVIDER.to_owned(),
        diarization_model: info.caps.model_revision.clone(),
        engine_version: env!("CARGO_PKG_VERSION").to_owned(),
        kernel_tier: cfg.gpu.kernel_tier.as_str().to_owned(),
        segmentation_math: info.caps.segmentation_math.clone(),
        embedding_math: info.caps.embedding_math.clone(),
        embed_window_rule: rule_name(rule).to_owned(),
        ..pb::Provenance::default()
    }
}

/// `SystemTime` as `YYYY-MM-DDTHH:MM:SSZ` (civil-from-days, Howard Hinnant's algorithm).
fn rfc3339(t: SystemTime) -> String {
    let secs = t
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| i64::try_from(d.as_secs()).unwrap_or(i64::MAX));
    let (days, rem) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}Z",
        rem / 3600,
        rem % 3600 / 60,
        rem % 60
    )
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    #[test]
    fn rfc3339_known_instants() {
        assert_eq!(rfc3339(UNIX_EPOCH), "1970-01-01T00:00:00Z");
        let t = UNIX_EPOCH + Duration::from_secs(1_788_566_400 + 3 * 3600 + 25 * 60 + 9);
        assert_eq!(rfc3339(t), "2026-09-05T03:25:09Z");
        let leap = UNIX_EPOCH + Duration::from_secs(1_709_164_800); // 2024-02-29
        assert_eq!(rfc3339(leap), "2024-02-29T00:00:00Z");
    }

    fn info(tune: TuneState) -> ModelInfo {
        ModelInfo {
            caps: DiarCapabilities {
                mode: "cuda".into(),
                segmentation_math: "fp32".into(),
                embedding_math: "tf32".into(),
                model_revision: "rev".into(),
                min_embed_samples: 1,
                step_samples: 16_000,
                batch_windows: 32,
                window_samples: 160_000,
            },
            models_dir: "/m".into(),
            verified_at: UNIX_EPOCH,
            tune,
        }
    }

    #[test]
    fn healthz_reports_the_tune_state_of_each_load() {
        let cfg = ot_engine_config::built_in().unwrap();
        for (state, word) in [
            (TuneState::Active, "active"),
            (TuneState::Absent, "absent"),
            (TuneState::Rejected, "rejected"),
        ] {
            let fields = info(state).health_fields(&cfg, false);
            assert_eq!(fields["diar"]["tune"], word);
        }
    }

    #[test]
    fn the_reported_versions_are_the_pins() {
        let manifest = include_str!("../../../../Cargo.toml");
        assert!(manifest.contains(&format!("speakrs = {{ version = \"={SPEAKRS_VERSION}\"")));
        assert!(manifest.contains(&format!("cudakit = {{ version = \"={CUDAKIT_VERSION}\"")));
    }
}
