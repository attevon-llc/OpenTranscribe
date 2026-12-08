//! Loading the speaker gender model from the configuration (`[models.gender]`, model set
//! `gender`): the production [`SpeakerGender`] the diarization wiring holds.
//!
//! Gender is optional. A set that is not verified at `models.gender.dir` leaves the engine
//! serving without genders (`/healthz` reports `models_gender: false`, and neither
//! `embed.gender` nor `jobs.gender` is advertised), with the reason logged. A verified set that
//! fails to load is a fault and is returned as one.

use std::path::Path;
use std::sync::Arc;

use ot_cpu::Compute;
use ot_engine_config::{EngineConfig, SpeakrsMode};
use ot_engine_diar::SpeakerGender;
use ot_engine_diar::gender_model::{GenderDevice, GenderProvenance, load_speaker_gender};

use crate::models::manifest::Manifest;
use crate::models::provision::{self, GENDER_SET, State};

/// Where the model runs: where speakrs runs, the CPU (on the engine's one CPU pool, `cpu_pool`)
/// or the card the process sees as ordinal 0.
#[must_use]
pub fn device(mode: SpeakrsMode, cpu_pool: &Arc<Compute>) -> GenderDevice {
    match mode {
        SpeakrsMode::Cpu => GenderDevice::Cpu {
            compute: Arc::clone(cpu_pool),
        },
        SpeakrsMode::Cuda | SpeakrsMode::CudaFast => GenderDevice::Cuda { ordinal: 0 },
    }
}

/// The gender model when its set is verified at `models.gender.dir`, `None` when it is not.
///
/// # Errors
///
/// The reason a verified set could not be loaded.
pub fn load_from_config(
    cfg: &EngineConfig,
    cpu_pool: &Arc<Compute>,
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
    let gender = load_speaker_gender(dir, &provenance, device.clone(), g.max_clip_seconds)
        .map_err(|e| format!("the gender model at {}: {e}", dir.display()))?;
    tracing::info!(
        ?device,
        max_clip_seconds = g.max_clip_seconds,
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
        assert!(load_from_config(&cfg, &pool)?.is_none());
        Ok(())
    }
}
