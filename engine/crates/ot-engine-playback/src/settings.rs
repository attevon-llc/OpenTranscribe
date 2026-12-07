//! The `[playback]` bounds, as plain values (the server fills them from the engine TOML).

use std::path::PathBuf;
use std::time::Duration;

/// Deployment bounds of the playback service (plan sections 3 and 4).
#[derive(Debug, Clone, PartialEq)]
pub struct PlaybackSettings {
    /// The cache root (`/scratch/playback`); wiped when the service starts.
    pub cache_dir: PathBuf,
    /// Largest total size of the cache, bytes.
    pub cache_max_bytes: u64,
    /// New sessions and jobs are refused (`playback_busy`, reason `disk`) while the cache's file
    /// system has less free space than this, bytes; 0 turns the check off.
    pub cache_min_free_bytes: u64,
    /// A file directory with no request for this long is evicted.
    pub cache_idle_ttl: Duration,
    /// How often the sweeper runs.
    pub sweep_interval: Duration,
    /// Largest source spooled, bytes; a larger one is refused (`playback_too_large`).
    pub source_max_bytes: u64,
    /// Length of one segment, seconds.
    pub segment_seconds: u32,
    /// Jobs (media children) running at once, across every user.
    pub max_sessions: usize,
    /// A request this many segments past a job's next segment restarts the job there.
    pub restart_gap_segments: u32,
    /// A job stops reading its child this many segments ahead of the last request.
    pub ahead_segments: u32,
    /// A session with no request for this long has its job ended.
    pub session_idle: Duration,
    /// A session with no request for this long is forgotten.
    pub session_ttl: Duration,
    /// Longest wait of a playlist request for the session to become ready.
    pub manifest_wait: Duration,
    /// Longest wait of a segment request for its segment.
    pub segment_wait: Duration,
    /// Largest MP4 box accepted from the child, bytes.
    pub max_box_bytes: u64,
    /// Largest segment, bytes.
    pub max_segment_bytes: u64,
    /// A copy rendition whose longest segment (the source's longest keyframe interval, at least
    /// `segment_seconds`) exceeds this many seconds is transcoded instead.
    pub copy_max_segment_s: u32,
    /// Encoder threads of one child.
    pub threads_per_session: u32,
    /// `RLIMIT_CPU` of a job: `max(120, remaining media seconds × cpu_rt_factor)`.
    pub cpu_rt_factor: f64,
    /// `RLIMIT_AS` of a child, MiB.
    pub address_space_mib: u32,
    /// `RLIMIT_AS` of a child that opens the card, MiB (CUDA reserves address space at init).
    pub gpu_address_space_mib: u32,
    /// Niceness of a playback child (`playback.nice`).
    pub nice: i32,
}

impl PlaybackSettings {
    /// Sessions the table holds (active or idle) before it evicts the least recently used idle
    /// one: eight per job slot (plan section 3.1).
    #[must_use]
    pub fn max_registered(&self) -> usize {
        self.max_sessions.saturating_mul(8).max(1)
    }
}
