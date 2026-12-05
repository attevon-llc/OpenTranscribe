//! Process measurements shared by the S8 and S13 runs: child CPU time and peak RSS.

use nix::sys::resource::{UsageWho, getrusage};
use nix::sys::time::TimeValLike;
use serde::Serialize;

/// Resource use of waited-for children and of this process.
#[derive(Debug, Clone, Copy, Serialize)]
pub struct Usage {
    /// User plus system CPU seconds of all waited-for children so far.
    pub children_cpu_s: f64,
    /// Peak RSS of the largest waited-for child, KiB (monotonic over the process lifetime).
    pub children_peak_rss_kib: i64,
    /// Peak RSS of this process, KiB.
    pub self_peak_rss_kib: Option<u64>,
}

/// Reads the counters now.
#[must_use]
pub fn usage() -> Usage {
    let (cpu, rss) = getrusage(UsageWho::RUSAGE_CHILDREN).map_or((0.0, 0), |u| {
        let micros = u.user_time().num_microseconds() + u.system_time().num_microseconds();
        (micros as f64 / 1e6, u.max_rss())
    });
    Usage {
        children_cpu_s: cpu,
        children_peak_rss_kib: rss,
        self_peak_rss_kib: spike_asr_common::sysinfo::peak_rss_kib(),
    }
}

/// Child CPU seconds between two readings.
#[must_use]
pub fn cpu_between(before: &Usage, after: &Usage) -> f64 {
    (after.children_cpu_s - before.children_cpu_s).max(0.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_waited_child_shows_up_in_the_counters() {
        let before = usage();
        let status = std::process::Command::new("sh")
            .args(["-c", "i=0; while [ $i -lt 200000 ]; do i=$((i+1)); done"])
            .status()
            .unwrap();
        assert!(status.success());
        let after = usage();
        assert!(cpu_between(&before, &after) > 0.0);
        assert!(after.children_peak_rss_kib > 0);
    }
}
