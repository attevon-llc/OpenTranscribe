//! Loading the speaker gender model from the configuration (`[models.gender]`, model set
//! `gender`): the production [`SpeakerGender`] the diarization wiring holds.
//!
//! Gender is optional. A set that is not verified at `models.gender.dir` leaves the engine
//! serving without genders (`/healthz` reports `models_gender: false`, and neither
//! `embed.gender` nor `jobs.gender` is advertised), with the reason logged. A verified set that
//! fails to load is a fault and is returned as one.

#[cfg(any(test, feature = "diar-backend"))]
use std::path::Path;
#[cfg(any(test, feature = "diar-backend"))]
use std::sync::Arc;

#[cfg(any(test, feature = "diar-backend"))]
use ot_cpu::Compute;
#[cfg(any(test, feature = "diar-backend"))]
use ot_engine_config::{EngineConfig, SpeakrsMode};
#[cfg(any(test, feature = "diar-backend"))]
use ot_engine_diar::SpeakerGender;
#[cfg(any(test, feature = "diar-backend"))]
use ot_engine_diar::gender_model::{
    GenderDevice, GenderProvenance, leased_bytes, load_speaker_gender,
};
#[cfg(any(test, feature = "diar-backend"))]
use ot_engine_gpu::{Governor, Lease, ModelId, Residency};

#[cfg(any(test, feature = "diar-backend"))]
use crate::diar::GENDER_MODEL_ID;
#[cfg(any(test, feature = "diar-backend"))]
use crate::models::manifest::Manifest;
#[cfg(any(test, feature = "diar-backend"))]
use crate::models::provision::{self, GENDER_SET, State};

#[cfg(any(test, feature = "diar-backend"))]
const MIB: u64 = 1 << 20;

/// Where the model runs: where speakrs runs, the CPU (on the engine's one CPU pool, `cpu_pool`)
/// or the card the process sees as ordinal 0.
#[cfg(any(test, feature = "diar-backend"))]
#[must_use]
pub(crate) fn device(mode: SpeakrsMode, cpu_pool: &Arc<Compute>) -> GenderDevice {
    match mode {
        SpeakrsMode::Cpu => GenderDevice::Cpu {
            compute: Arc::clone(cpu_pool),
        },
        SpeakrsMode::Cuda | SpeakrsMode::CudaFast => GenderDevice::Cuda { ordinal: 0 },
    }
}

/// The card memory the model leases before it loads: `[models.gender.vram]`, as two leases
/// (weights, then workspace) from `governor`, when it runs on the card; nothing on the CPU or
/// without a ledger. A set whose shapes need more than the rows hold is refused, naming both.
#[cfg(any(test, feature = "diar-backend"))]
fn leases(
    dir: &Path,
    provenance: &GenderProvenance,
    device: &GenderDevice,
    (weights_mb, workspace_mb): (u64, u64),
    governor: Option<&dyn Governor>,
) -> Result<Vec<Lease>, String> {
    let (GenderDevice::Cuda { .. }, Some(governor)) = (device, governor) else {
        return Ok(Vec::new());
    };
    let needed = leased_bytes(dir, provenance)
        .map_err(|e| format!("the gender model at {}: {e}", dir.display()))?;
    let (weights, workspace) = (weights_mb * MIB, workspace_mb * MIB);
    if weights + workspace < needed {
        return Err(format!(
            "the gender model at {} needs {} MiB on the card (its shapes and the libraries' \
             memory) but models.gender.vram leases {} MiB; raise it",
            dir.display(),
            needed.div_ceil(MIB),
            weights_mb + workspace_mb
        ));
    }
    let id = ModelId::new(GENDER_MODEL_ID);
    let refused = |e: ot_engine_gpu::VramError| {
        format!("the VRAM ledger refused the gender model's lease: {e}")
    };
    Ok(vec![
        governor
            .lease_weights(&id, weights, Residency::Pinned)
            .map_err(refused)?,
        governor.lease_fixed(&id, workspace).map_err(refused)?,
    ])
}

/// The gender model when its set is verified at `models.gender.dir`, `None` when it is not. On
/// the card it leases its own memory from `governor` (its shapes plus the libraries', measured:
/// `ot_encoder::families::wav2vec2::LIBRARY_BYTES`) before it loads, and holds the lease as long
/// as the model lives, so speakrs' lease no longer carries it.
///
/// # Errors
///
/// The reason a verified set could not be loaded, or the ledger refused the lease.
#[cfg(any(test, feature = "diar-backend"))]
pub(crate) fn load_from_config(
    cfg: &EngineConfig,
    cpu_pool: &Arc<Compute>,
    governor: Option<&dyn Governor>,
) -> Result<Option<SpeakerGender>, String> {
    let g = &cfg.models.gender;
    let dir = Path::new(&g.dir);
    let status = provision::serve_status(GENDER_SET, "models.gender.dir", dir);
    if status.state != State::Verified {
        tracing::warn!(
            state = status.state.as_str(),
            reason = %status.reason,
            "the gender model is not provisioned; speakers are served without gender"
        );
        return Ok(None);
    }
    let manifest = Manifest::embedded().map_err(|e| e.to_string())?;
    let set = manifest.set(GENDER_SET).map_err(|e| e.to_string())?;
    let provenance = GenderProvenance {
        repository: set.repository.clone(),
        revision: set.revision.clone(),
        license: set.license.clone(),
    };
    let device = device(cfg.models.speakrs_community1.mode, cpu_pool);
    let rows = &g.vram;
    let mb = |r: &ot_engine_config::Resolvable<u64>| r.value().copied().unwrap_or(0);
    let leases = leases(
        dir,
        &provenance,
        &device,
        (mb(&rows.weights_mb), mb(&rows.workspace_mb)),
        governor,
    )?;
    let leased_mib = leases
        .iter()
        .map(|l| l.bytes())
        .sum::<u64>()
        .div_ceil(1 << 20);
    let gender = load_speaker_gender(dir, &provenance, device.clone(), g.max_clip_seconds)
        .map_err(|e| format!("the gender model at {}: {e}", dir.display()))?
        .holding(leases);
    tracing::info!(
        ?device,
        max_clip_seconds = g.max_clip_seconds,
        lease_mib = leased_mib,
        "gender model loaded"
    );
    Ok(Some(gender))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_model_runs_where_speakrs_runs() -> Result<(), ot_cpu::CpuError> {
        let pool = Arc::new(Compute::new(2)?);
        assert!(
            matches!(device(SpeakrsMode::Cpu, &pool), GenderDevice::Cpu { compute } if Arc::ptr_eq(&compute, &pool)),
            "on the CPU, on the engine's pool"
        );
        for mode in [SpeakrsMode::Cuda, SpeakrsMode::CudaFast] {
            assert!(matches!(
                device(mode, &pool),
                GenderDevice::Cuda { ordinal: 0 }
            ));
        }
        Ok(())
    }

    fn tiny_set() -> (std::path::PathBuf, GenderProvenance) {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../ot-encoder/tests/fixtures/tiny-wav2vec2/w2v-cls");
        let provenance = GenderProvenance {
            repository: "tiny/w2v-cls".into(),
            revision: "0".repeat(40),
            license: "Apache-2.0".into(),
        };
        (dir, provenance)
    }

    fn ledger(budget_mb: u64) -> ot_engine_gpu::EvictingGovernor {
        let budget = ot_engine_gpu::VramBudget {
            vram_budget_mb: budget_mb,
            headroom_mb: 0,
            reserved_external_mb: 0,
            pcm_arena_mb: 0,
        };
        let probe = Arc::new(ot_engine_gpu::fake::FakeProbe::new(1 << 40, 1 << 40));
        ot_engine_gpu::EvictingGovernor::new(budget, probe).unwrap()
    }

    const CARD: GenderDevice = GenderDevice::Cuda { ordinal: 0 };

    /// The `[models.gender.vram]` rows (weights, workspace) that exactly cover what the fixture's
    /// shapes need on the card, derived the way `leases` derives the need.
    fn rows_for(dir: &Path, provenance: &GenderProvenance) -> Result<(u64, u64), String> {
        let needed_mb = leased_bytes(dir, provenance)
            .map_err(|e| e.to_string())?
            .div_ceil(MIB);
        Ok((needed_mb - 3, 3))
    }

    #[test]
    fn on_the_card_the_model_leases_its_rows_and_gives_them_back() -> Result<(), String> {
        let (dir, provenance) = tiny_set();
        let gov = ledger(1024);
        let rows = rows_for(&dir, &provenance)?;
        let rows_bytes = (rows.0 + rows.1) * MIB;
        let held = leases(&dir, &provenance, &CARD, rows, Some(&gov))?;
        assert_eq!(held.iter().map(Lease::bytes).sum::<u64>(), rows_bytes);
        let snapshot = gov.snapshot();
        assert_eq!(snapshot.leased_bytes(), rows_bytes);
        assert_eq!(snapshot.leases[0].model, ModelId::new(GENDER_MODEL_ID));
        drop(held);
        assert_eq!(gov.snapshot().leased_bytes(), 0);
        Ok(())
    }

    #[test]
    fn off_the_card_or_without_a_ledger_it_leases_nothing_and_a_full_ledger_refuses()
    -> Result<(), String> {
        let (dir, provenance) = tiny_set();
        let gov = ledger(1024);
        let rows = rows_for(&dir, &provenance)?;
        let pool = Arc::new(Compute::new(2).map_err(|e| e.to_string())?);
        let cpu = device(SpeakrsMode::Cpu, &pool);
        assert!(leases(&dir, &provenance, &cpu, rows, Some(&gov))?.is_empty());
        assert!(leases(&dir, &provenance, &CARD, rows, None)?.is_empty());
        let full = ledger(1);
        let refused = leases(&dir, &provenance, &CARD, rows, Some(&full));
        assert!(
            refused
                .as_ref()
                .is_err_and(|e| e.contains("ledger refused")),
            "{refused:?}"
        );
        Ok(())
    }

    #[test]
    fn rows_smaller_than_what_the_shapes_need_are_refused_naming_both() -> Result<(), String> {
        let (dir, provenance) = tiny_set();
        let needed = leased_bytes(&dir, &provenance).map_err(|e| e.to_string())?;
        let gov = ledger(1024);
        let small = needed.div_ceil(MIB) - 1;
        let refused = leases(&dir, &provenance, &CARD, (small, 0), Some(&gov));
        let message = refused.as_ref().err().cloned().unwrap_or_default();
        assert!(message.contains("models.gender.vram"), "{refused:?}");
        assert!(
            message.contains(&format!("{} MiB on the card", needed.div_ceil(MIB))),
            "{message}"
        );
        assert_eq!(gov.snapshot().leased_bytes(), 0, "nothing was leased");
        Ok(())
    }

    #[test]
    fn an_unprovisioned_set_serves_without_gender() -> Result<(), String> {
        let root = tempfile::tempdir().map_err(|e| e.to_string())?;
        let mut cfg = ot_engine_config::load(&ot_engine_config::LoadInputs {
            operator_file: None,
            env: &ot_engine_config::MapEnv::default(),
            gpu: None,
        })
        .map_err(|e| e.to_string())?
        .config;
        cfg.models.gender.dir = root
            .path()
            .join("gender/ebbf41293c8dbea45c5bb0de6e3ef77bf89cc2ee")
            .display()
            .to_string();
        let pool = Arc::new(Compute::new(1).map_err(|e| e.to_string())?);
        assert!(load_from_config(&cfg, &pool, None)?.is_none());
        Ok(())
    }
}
