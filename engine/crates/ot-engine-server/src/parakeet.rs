//! The Parakeet backend's configuration, read from the engine config (
//! "Profile mapping"). The mapping lives here, not in `ot-engine-asr`, so that crate stays free
//! of the config crate.

use std::path::{Path, PathBuf};
use std::time::Duration;

use ot_engine_asr::parakeet::config::{ParakeetConfig, SchedulerSettings};
use ot_engine_asr::parakeet::slices::SliceRules;
use ot_engine_config::{EngineConfig, ParakeetModelConfig, Resolvable};

/// The Parakeet models the configuration serves, the default first: the default is the family's
/// answer for a request that names no model (v3 speaks 25 languages, v2 only English). The 110M
/// is served only when its table is configured.
#[must_use]
pub fn models(cfg: &EngineConfig) -> Vec<&'static str> {
    let mut ids = vec!["parakeet-tdt-0_6b-v3", "parakeet-tdt-0_6b-v2"];
    if cfg.models.parakeet_tdt_ctc_110m.is_some() {
        ids.push("parakeet-tdt-ctc-110m");
    }
    ids
}

fn known<T: Copy>(id: &str, key: &str, v: &Resolvable<T>) -> Result<T, String> {
    match v {
        Resolvable::Value(v) => Ok(*v),
        Resolvable::Pending(row) => Err(format!("models.{id}.{key} is pending ({row})")),
    }
}

/// The configuration table of a Parakeet model id.
///
/// # Errors
///
/// An id that is not a Parakeet model, or the 110M while its table is not configured.
pub fn model_table<'a>(cfg: &'a EngineConfig, id: &str) -> Result<&'a ParakeetModelConfig, String> {
    match id {
        "parakeet-tdt-0_6b-v3" => Ok(&cfg.models.parakeet_tdt_0_6b_v3),
        "parakeet-tdt-0_6b-v2" => Ok(&cfg.models.parakeet_tdt_0_6b_v2),
        "parakeet-tdt-ctc-110m" => cfg
            .models
            .parakeet_tdt_ctc_110m
            .as_ref()
            .ok_or_else(|| "models.parakeet-tdt-ctc-110m is not configured".to_owned()),
        other => Err(format!("{other} is not a Parakeet model")),
    }
}

/// Where model `id`'s files are staged as symlinks in the layout scriptrs reads: under
/// `scratch.spool_dir`, the engine's own writable volume. Never under `scratch.root`, which
/// compose mounts read-only into the engine (every load failed with EROFS there).
#[must_use]
pub(crate) fn stage_dir(cfg: &EngineConfig, id: &str) -> PathBuf {
    Path::new(&cfg.scratch.spool_dir)
        .join("parakeet-stage")
        .join(id)
}

/// The configuration of the Parakeet backend of model `id`: `batching.max_batch` and `max_queue_delay_us` are
/// scriptrs' `max_batch` and `batch_wait`, and `vram.weights_mb` plus `scriptrs.cache_budget_mb`
/// size the model's one lease (scriptrs keeps its shape caches until the model is unloaded). Its
/// `stage_dir` is `stage_dir`.
///
/// # Errors
///
/// An id that is not a Parakeet model, or a value that is still pending, named by its key and
/// the row that will supply it.
pub fn parakeet_config(cfg: &EngineConfig, id: &str) -> Result<ParakeetConfig, String> {
    let m = model_table(cfg, id)?;
    let (s, l) = (&m.scriptrs, &m.slices);
    Ok(ParakeetConfig {
        model_dir: PathBuf::from(&s.dir),
        stage_dir: stage_dir(cfg, id),
        scheduler: SchedulerSettings {
            max_batch: known(id, "batching.max_batch", &m.batching.max_batch)?,
            batch_wait: Duration::from_micros(
                known(
                    id,
                    "batching.max_queue_delay_us",
                    &m.batching.max_queue_delay_us,
                )?
                .into(),
            ),
            decoder_rows: s.decoder_rows,
            frames_per_batch: s.frames_per_batch,
            min_batch: s.min_batch,
            feature_workers: s.feature_workers,
            max_requests: s.max_requests,
            cache_budget_mb: s.cache_budget_mb,
        },
        slices: SliceRules::from_profile(
            l.target_s,
            l.min_s,
            l.max_s,
            l.min_cut_silence_ms,
            l.skip_silence_s,
        ),
        slices_in_flight_per_job: l.in_flight_per_job,
        max_slices_in_flight: l.max_in_flight,
        live_open_slices_in_flight: m.batching.live_open_max_batch.min(l.max_in_flight),
        live_open_launch_windows: s.live_open_launch_windows,
        max_queue_size: m.batching.max_queue_size,
        weights_mb: known(id, "vram.weights_mb", &m.vram.weights_mb)?,
        backfill_min_share: cfg.admission.backfill_min_share,
    })
}
