//! When a segment request starts or restarts a job: Jellyfin's `DynamicHlsController` rules
//! (`GetDynamicSegment`), with our own names.
//!
//! A request for segment `n` that is not cached restarts the session's job at `n` when the session
//! has no job, when `n` is behind the job (`n < next`), or when `n` is more than
//! `restart_gap_segments` past it (Jellyfin: `24 / segmentLength` segments). Otherwise the
//! request waits for the running job, which reaches `n` soon.

/// What to do about an uncached segment.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    /// Wait for the running job.
    Wait,
    /// End the running job (if any) and start one at the requested segment.
    Restart,
}

/// The decision for segment `n` given the running job's next segment (`None`: no job, or a job
/// that has ended).
#[must_use]
pub fn decide(job_next: Option<u32>, n: u32, restart_gap_segments: u32) -> Action {
    match job_next {
        None => Action::Restart,
        Some(next) if n < next => Action::Restart,
        Some(next) if n - next > restart_gap_segments => Action::Restart,
        Some(_) => Action::Wait,
    }
}
