//! The Parakeet backend's configuration, read from the engine config (wave-2 plan section 10.3,
//! "Profile mapping"). The mapping lives here, not in `ot-engine-asr`, so that crate stays free
//! of the config crate.

use std::path::PathBuf;
use std::time::Duration;

use ot_engine_asr::parakeet::config::{ParakeetConfig, SchedulerSettings};
use ot_engine_asr::parakeet::slices::SliceRules;
use ot_engine_config::{EngineConfig, Resolvable};

const KEY: &str = "models.parakeet-tdt-0_6b-v3";

fn known<T: Copy>(key: &str, v: &Resolvable<T>) -> Result<T, String> {
    match v {
        Resolvable::Value(v) => Ok(*v),
        Resolvable::Pending(row) => Err(format!("{KEY}.{key} is pending ({row})")),
    }
}

/// The configuration of the Parakeet backend: `batching.max_batch` and `max_queue_delay_us` are
/// scriptrs' `max_batch` and `batch_wait`, `vram.weights_mb` sizes the weights lease and
/// `scriptrs.cache_budget_mb` the workspace lease. `stage_dir` is where scriptrs' expected
/// layout is staged as symlinks.
///
/// # Errors
///
/// A value that is still pending, named by its key and the row that will supply it.
pub fn parakeet_config(cfg: &EngineConfig, stage_dir: PathBuf) -> Result<ParakeetConfig, String> {
    let m = &cfg.models.parakeet_tdt_0_6b_v3;
    let (s, l) = (&m.scriptrs, &m.slices);
    Ok(ParakeetConfig {
        model_dir: PathBuf::from(&s.dir),
        stage_dir,
        scheduler: SchedulerSettings {
            max_batch: known("batching.max_batch", &m.batching.max_batch)?,
            batch_wait: Duration::from_micros(
                known(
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
        max_queue_size: m.batching.max_queue_size,
        weights_mb: known("vram.weights_mb", &m.vram.weights_mb)?,
        backfill_min_share: cfg.admission.backfill_min_share,
    })
}
