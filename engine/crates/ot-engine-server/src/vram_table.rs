//! The per-model lease table of `/healthz` (`vram_leases`): for each model the card's ledger
//! holds memory for, its precision, what it leases and, where the engine measured it, what it
//! takes. The CUDA context is a row of its own (`cuda-context`, leased 0): it is opened before
//! any model, belongs to no lease, and is covered by `gpu.headroom_mb`.
//!
//! Only speakrs (the lease watch's high-water mark, `ot_engine_vram_lease_error_bytes`) and the
//! context (measured at start) have a measurement; every other model reports `null` rather than
//! a guess.

use std::collections::BTreeMap;

use ot_engine_config::{EngineConfig, MathMode, NativeWeights};
use ot_engine_core::metrics::LeaseRow;
use ot_engine_gpu::VramSnapshot;

const MIB: u64 = 1 << 20;

/// The `model` of the CUDA context's row.
pub(crate) const CONTEXT_ROW: &str = "cuda-context";

/// The model id of the diarization models' row, whose measurement the lease watch reports.
const SPEAKRS: &str = "speakrs-community1";

fn mib(bytes: u64) -> u64 {
    bytes.div_ceil(MIB)
}

fn math(m: MathMode) -> &'static str {
    match m {
        MathMode::Fp32 => "fp32",
        MathMode::Tf32 => "tf32",
    }
}

/// The precision `model` runs in, from the configuration; `None` for a model it does not say.
#[must_use]
pub(crate) fn precision_of(cfg: &EngineConfig, model: &str) -> Option<String> {
    let m = &cfg.models;
    match model {
        SPEAKRS => Some(format!(
            "segmentation {}, embedding {}",
            math(m.speakrs_community1.segmentation_math),
            m.speakrs_community1
                .embedding_math
                .value()
                .map_or("unset", |e| math(*e))
        )),
        "gender" => Some("fp16".to_owned()),
        id if id.starts_with("align-") => Some("fp16".to_owned()),
        id if id.starts_with("parakeet") || id.starts_with("nemotron") => Some("fp16".to_owned()),
        id if id.starts_with("whisper") => Some(
            match m.whisper_large_v3_turbo.native.weights {
                NativeWeights::F16 => "fp16",
                NativeWeights::I8 => "int8 encoder linears, fp16 rest",
            }
            .to_owned(),
        ),
        _ => None,
    }
}

/// The table: one row per model the ledger holds a lease for (sorted by id), then the CUDA
/// context when its size is known.
///
/// `speakrs_error_bytes` is the lease watch's measured-minus-leased gauge (0 until it has
/// measured), `context_bytes` what opening the context took (0 when NVML could not say).
#[must_use]
pub(crate) fn rows(
    snapshot: &VramSnapshot,
    cfg: &EngineConfig,
    speakrs_error_bytes: i64,
    context_bytes: u64,
) -> Vec<LeaseRow> {
    let mut leased: BTreeMap<&str, u64> = BTreeMap::new();
    for lease in &snapshot.leases {
        *leased.entry(lease.model.as_str()).or_default() += lease.bytes;
    }
    let mut out: Vec<LeaseRow> = leased
        .into_iter()
        .map(|(model, bytes)| {
            let measured = (model == SPEAKRS && speakrs_error_bytes != 0).then(|| {
                mib(u64::try_from(i128::from(bytes) + i128::from(speakrs_error_bytes)).unwrap_or(0))
            });
            LeaseRow {
                model: model.to_owned(),
                precision: precision_of(cfg, model),
                leased_mib: mib(bytes),
                measured_mib: measured,
            }
        })
        .collect();
    if context_bytes > 0 {
        out.push(LeaseRow {
            model: CONTEXT_ROW.to_owned(),
            precision: None,
            leased_mib: 0,
            measured_mib: Some(mib(context_bytes)),
        });
    }
    out
}

/// `rows` as the JSON array `/healthz` carries.
#[must_use]
pub(crate) fn json(rows: &[LeaseRow]) -> serde_json::Value {
    rows.iter()
        .map(|r| {
            serde_json::json!({
                "model": r.model,
                "precision": r.precision,
                "leased_mib": r.leased_mib,
                "measured_mib": r.measured_mib,
            })
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use ot_engine_gpu::{LeaseInfo, LeaseKind, ModelId, Residency};

    use super::*;

    fn config() -> EngineConfig {
        let mut cfg = ot_engine_config::load(&ot_engine_config::LoadInputs {
            operator_file: None,
            env: &ot_engine_config::MapEnv::default(),
            gpu: None,
        })
        .unwrap()
        .config;
        // The 3080 Ti profile's math, which the defaults leave open.
        cfg.models.speakrs_community1.segmentation_math = MathMode::Fp32;
        cfg.models.speakrs_community1.embedding_math =
            ot_engine_config::Resolvable::Value(MathMode::Tf32);
        cfg
    }

    fn lease(model: &str, kind: LeaseKind, mib: u64) -> LeaseInfo {
        LeaseInfo {
            model: ModelId::new(model),
            kind,
            residency: matches!(kind, LeaseKind::Weights).then_some(Residency::Pinned),
            bytes: mib * MIB,
        }
    }

    fn snapshot(leases: Vec<LeaseInfo>) -> VramSnapshot {
        VramSnapshot {
            usable_bytes: 0,
            leased_weights_bytes: 0,
            leased_workspace_bytes: 0,
            leased_index_bytes: 0,
            live_reserved_bytes: 0,
            leases,
            device: None,
            pool: None,
        }
    }

    #[test]
    fn a_models_leases_sum_into_one_row_with_its_precision() {
        let snap = snapshot(vec![
            lease("whisper-large-v3-turbo", LeaseKind::Weights, 3068),
            lease("speakrs-community1", LeaseKind::Weights, 33),
            lease("speakrs-community1", LeaseKind::Workspace, 2698),
            lease("gender", LeaseKind::Weights, 740),
        ]);
        let table = rows(&snap, &config(), 0, 0);
        let by = |m: &str| table.iter().find(|r| r.model == m).unwrap();
        assert_eq!(table.len(), 3);
        assert_eq!(by("speakrs-community1").leased_mib, 2731);
        assert_eq!(
            by("speakrs-community1").precision.as_deref(),
            Some("segmentation fp32, embedding tf32")
        );
        assert_eq!(
            by("whisper-large-v3-turbo").precision.as_deref(),
            Some("fp16")
        );
        assert_eq!(by("gender").leased_mib, 740);
    }

    #[test]
    fn only_speakrs_and_the_context_carry_a_measurement_and_a_model_without_one_says_null() {
        let snap = snapshot(vec![
            lease("speakrs-community1", LeaseKind::Weights, 2731),
            lease("gender", LeaseKind::Weights, 740),
        ]);
        // The lease watch reads 2482 MiB taken against 2731 leased: error -249 MiB.
        let table = rows(&snap, &config(), -249 * MIB.cast_signed(), 253 * MIB);
        let by = |m: &str| table.iter().find(|r| r.model == m).unwrap();
        assert_eq!(by("speakrs-community1").measured_mib, Some(2482));
        assert_eq!(by("gender").measured_mib, None);
        assert_eq!(by(CONTEXT_ROW).measured_mib, Some(253));
        assert_eq!(by(CONTEXT_ROW).leased_mib, 0, "the context is in no lease");
        // Before the watch has measured anything its gauge reads 0, which is not a measurement.
        let unmeasured = rows(&snap, &config(), 0, 0);
        assert!(unmeasured.iter().all(|r| r.measured_mib.is_none()));
        assert!(unmeasured.iter().all(|r| r.model != CONTEXT_ROW));
    }

    #[test]
    fn the_json_names_the_four_fields() {
        let table = rows(
            &snapshot(vec![lease("gender", LeaseKind::Weights, 1)]),
            &config(),
            0,
            0,
        );
        assert_eq!(
            json(&table),
            serde_json::json!([{
                "model": "gender",
                "precision": "fp16",
                "leased_mib": 1,
                "measured_mib": null,
            }])
        );
    }
}
