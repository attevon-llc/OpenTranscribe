//! What the Parakeet backend is built with: scriptrs' scheduler shape, the slice rules and the
//! two in-flight bounds, all checked once at load ("Profile mapping").

use std::path::PathBuf;
use std::time::Duration;

use crate::parakeet::slices::SliceRules;

/// Why a configuration cannot start a backend.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("parakeet config: {key}: {message}")]
pub struct ConfigError {
    /// The dotted key, relative to `[models.<id>]`.
    pub key: &'static str,
    /// The rule it breaks.
    pub message: String,
}

fn bad<T>(key: &'static str, message: impl Into<String>) -> Result<T, ConfigError> {
    Err(ConfigError {
        key,
        message: message.into(),
    })
}

/// The shape of scriptrs' scheduler: `[models.<id>.batching]` and `[models.<id>.scriptrs]`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SchedulerSettings {
    /// `batching.max_batch`: windows (30 s) one encoder batch of the shortest buckets holds.
    pub max_batch: u32,
    /// `batching.max_queue_delay_us`: how long a part-full encoder batch waits for more windows.
    pub batch_wait: Duration,
    /// `scriptrs.decoder_rows`: windows the decoder works on at once; at least `max_batch`.
    pub decoder_rows: u32,
    /// `scriptrs.frames_per_batch`: mel frames one full encoder batch covers.
    pub frames_per_batch: u32,
    /// `scriptrs.min_batch`: fewest windows a bucket's encoder batch grows to.
    pub min_batch: u32,
    /// `scriptrs.feature_workers`: threads that compute window features ahead of the model.
    pub feature_workers: u32,
    /// `scriptrs.max_requests`: unfinished slices the scheduler holds at once.
    pub max_requests: u32,
    /// `scriptrs.cache_budget_mb`: device memory each of scriptrs' two shape caches may hold,
    /// MB (the U1 `CacheBudget::Bytes`); the model's lease is its weights plus this.
    pub cache_budget_mb: u32,
}

impl Default for SchedulerSettings {
    /// scriptrs' own defaults (`SchedulerConfig::DEFAULT_*`), with a 1 GB cache budget.
    fn default() -> Self {
        Self {
            max_batch: 32,
            batch_wait: Duration::from_millis(5),
            decoder_rows: 64,
            frames_per_batch: 8192,
            min_batch: 6,
            feature_workers: 4,
            max_requests: 1024,
            cache_budget_mb: 1024,
        }
    }
}

impl SchedulerSettings {
    /// Checks the rules scriptrs enforces at its first request, now, at config load.
    ///
    /// # Errors
    ///
    /// The first key that breaks a rule: a zero size, `min_batch > max_batch`, or
    /// `decoder_rows < max_batch`.
    pub(crate) fn validate(&self) -> Result<(), ConfigError> {
        for (key, v) in [
            ("batching.max_batch", self.max_batch),
            ("scriptrs.decoder_rows", self.decoder_rows),
            ("scriptrs.frames_per_batch", self.frames_per_batch),
            ("scriptrs.min_batch", self.min_batch),
            ("scriptrs.feature_workers", self.feature_workers),
            ("scriptrs.max_requests", self.max_requests),
            ("scriptrs.cache_budget_mb", self.cache_budget_mb),
        ] {
            if v == 0 {
                return bad(key, "must be at least 1");
            }
        }
        if self.min_batch > self.max_batch {
            return bad("scriptrs.min_batch", "must not exceed batching.max_batch");
        }
        if self.decoder_rows < self.max_batch {
            return bad(
                "scriptrs.decoder_rows",
                "must hold at least batching.max_batch windows (scriptrs refuses less)",
            );
        }
        Ok(())
    }
}

/// Everything a `ParakeetBackend` needs besides the model itself.
#[derive(Debug, Clone, PartialEq)]
pub struct ParakeetConfig {
    /// The directory holding the pinned files: `model.safetensors` and the vocabulary
    /// (`parakeet_vocab.json` for v3, `vocab.txt` for v2), the hub snapshot's layout.
    pub model_dir: PathBuf,
    /// Where the layout scriptrs expects (`parakeet-v3/...`) is staged as symlinks to
    /// `model_dir`; created on load.
    pub stage_dir: PathBuf,
    /// scriptrs' scheduler.
    pub scheduler: SchedulerSettings,
    /// The slice planner's rules.
    pub slices: SliceRules,
    /// Slices of one job in the runner's queue or on the device at once; also bounds its host
    /// `f32`.
    pub slices_in_flight_per_job: u32,
    /// Batch slices on the device at once over all jobs, the bound on host `f32` of batch work.
    /// Live windows have a pool of the same size of their own, so twice this is at most
    /// `scheduler.max_requests`.
    pub max_slices_in_flight: u32,
    /// Batch slices on the device at once while a live session is open (the Parakeet reading of
    /// `batching.live_open_max_batch`: a batch launch of Parakeet is one slice), scaled by the
    /// live control loop's share; at least 1, so batch is never starved, and at most
    /// `max_slices_in_flight`.
    pub live_open_slices_in_flight: u32,
    /// The most 30 s windows of batch slices one encoder launch holds while a live session is
    /// open (`scriptrs.live_open_launch_windows`): a live window waits for the launch on the
    /// device, so a smaller launch is a shorter wait. No cap while no session is open.
    pub live_open_launch_windows: u32,
    /// Slices each admission class may queue before a submission is refused with a retry hint
    /// (`batching.max_queue_size`).
    pub max_queue_size: u32,
    /// `vram.weights_mb`: device bytes the weights take, MB.
    pub weights_mb: u64,
    /// `admission.backfill_min_share`, for the runner's class queue.
    pub backfill_min_share: f64,
}

impl ParakeetConfig {
    /// A configuration with the plan's slice defaults (300 s target, 240 to 600 s, 300 ms
    /// pause, 10 s skip) and two slices per job on at most four.
    #[must_use]
    pub fn new(model_dir: PathBuf, stage_dir: PathBuf, weights_mb: u64) -> Self {
        Self {
            model_dir,
            stage_dir,
            scheduler: SchedulerSettings::default(),
            slices: SliceRules::from_profile(300, 240, 600, 300, 10),
            slices_in_flight_per_job: 2,
            max_slices_in_flight: 4,
            live_open_slices_in_flight: 1,
            live_open_launch_windows: 1,
            max_queue_size: 256,
            weights_mb,
            backfill_min_share: 0.1,
        }
    }

    /// Checks the whole configuration.
    ///
    /// # Errors
    ///
    /// The first key that breaks a rule.
    pub fn validate(&self) -> Result<(), ConfigError> {
        self.scheduler.validate()?;
        let s = &self.slices;
        if !(s.min_s <= s.target_s && s.target_s <= s.max_s && s.min_s > 0) {
            return bad(
                "slices",
                "needs 0 < slice_min_s <= slice_target_s <= slice_max_s",
            );
        }
        if s.min_cut_silence_ms == 0 {
            return bad("slices.min_cut_silence_ms", "must be at least 1");
        }
        if self.slices_in_flight_per_job == 0
            || self.max_slices_in_flight == 0
            || self.live_open_slices_in_flight == 0
        {
            return bad("slices_in_flight", "every bound must be at least 1");
        }
        if self.max_slices_in_flight.saturating_mul(2) > self.scheduler.max_requests {
            return bad(
                "max_slices_in_flight",
                "twice it (batch and live) must not exceed scriptrs.max_requests, or a slice \
                 could wait on a full scheduler",
            );
        }
        if self.live_open_launch_windows == 0 {
            return bad("scriptrs.live_open_launch_windows", "must be at least 1");
        }
        if self.max_queue_size == 0 {
            return bad("batching.max_queue_size", "must be at least 1");
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config() -> ParakeetConfig {
        ParakeetConfig::new("/m".into(), "/s".into(), 1200)
    }

    #[test]
    fn the_defaults_are_valid() {
        assert_eq!(config().validate(), Ok(()));
    }

    #[test]
    fn profile_maps_to_scheduler_config_and_rejects_rows_below_max_batch() {
        let mut c = config();
        c.scheduler.decoder_rows = 16;
        c.scheduler.max_batch = 32;
        let err = c.validate().unwrap_err();
        assert_eq!(err.key, "scriptrs.decoder_rows");
        c.scheduler.decoder_rows = 32;
        assert_eq!(c.validate(), Ok(()));
        c.scheduler.min_batch = 33;
        assert_eq!(c.validate().unwrap_err().key, "scriptrs.min_batch");
    }

    #[test]
    fn in_flight_slices_cannot_exceed_the_schedulers_capacity() {
        let mut c = config();
        c.scheduler.max_requests = 7;
        assert_eq!(c.validate().unwrap_err().key, "max_slices_in_flight");
        c.scheduler.max_requests = 8;
        assert_eq!(
            c.validate(),
            Ok(()),
            "four batch slices and four live windows"
        );
    }

    #[test]
    fn slice_bounds_must_be_ordered() {
        let mut c = config();
        c.slices.min_s = 700;
        assert_eq!(c.validate().unwrap_err().key, "slices");
    }
}
