//! The CPU budget (`[cpu]`): how many of the machine's cores the engine's own threads use and at
//! which priority, so a laptop or desktop running the engine is not pegged.
//!
//! - **Threads.** `cores` is `cpu.<profile>.cores_share` of the cores the process may run on
//!   (`std::thread::available_parallelism`, which honours the cgroup CPU quota and the affinity
//!   mask), at least one. It sizes the async runtime's workers
//!   (`tokio::runtime::Builder::worker_threads`) and caps the engine's CPU pools: the `Text`
//!   CPU pool (`text.cpu_threads`) and diarization clustering.
//! - **Priority.** [`CpuBudget::lower_priority`] raises the calling thread's niceness to
//!   `cpu.<profile>.nice` before the runtime starts. Under Linux/NPTL the nice value is a
//!   per-thread attribute that a new thread inherits from the one creating it (setpriority(2),
//!   NOTES), so every runtime worker, blocking-pool thread and model thread spawned after it
//!   runs at that niceness. It never lowers a niceness the process started with (that would need
//!   `CAP_SYS_NICE`, which the container drops).
//! - **Background work.** `backfill_max_running` caps the backfill calls each `Text` role runs at
//!   once, always; without it backfill is throttled only while audio work is in flight.
//!
//! Docs: <https://docs.rs/tokio/1.54.1/tokio/runtime/struct.Builder.html#method.worker_threads>,
//! <https://doc.rust-lang.org/std/thread/fn.available_parallelism.html>,
//! <https://docs.rs/rustix/1.1.6/rustix/process/fn.setpriority_process.html>,
//! <https://man7.org/linux/man-pages/man2/setpriority.2.html>.

use std::num::NonZeroUsize;

use ot_engine_config::{CpuBudgetConfig, CpuConfig, CpuProfile};

/// The budget in force.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CpuBudget {
    /// The profile it came from.
    pub profile: CpuProfile,
    /// Threads the engine's own CPU work may use.
    pub cores: NonZeroUsize,
    /// Niceness of every engine thread.
    pub nice: i32,
    /// Backfill calls each `Text` role runs at once, always; `None` throttles backfill only while
    /// audio work is in flight.
    pub backfill_max_running: Option<NonZeroUsize>,
}

impl CpuBudget {
    /// The budget `cpu.profile` picks, over `available` cores.
    #[must_use]
    pub fn from_config(c: &CpuConfig, available: NonZeroUsize) -> Self {
        let b: &CpuBudgetConfig = match c.profile {
            CpuProfile::Server => &c.server,
            CpuProfile::Desktop => &c.desktop,
        };
        // Validation keeps the share in (0, 1]; a core count is far below 2^52.
        #[expect(
            clippy::cast_precision_loss,
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "a share of a core count, floored, is a small non-negative integer"
        )]
        let share = (available.get() as f64 * b.cores_share).floor() as usize;
        Self {
            profile: c.profile,
            cores: NonZeroUsize::new(share.min(available.get())).unwrap_or(NonZeroUsize::MIN),
            nice: i32::from(b.nice),
            backfill_max_running: usize::try_from(b.backfill_max_running)
                .ok()
                .and_then(NonZeroUsize::new),
        }
    }

    /// The budget over the cores this process may run on.
    #[must_use]
    pub fn for_this_host(c: &CpuConfig) -> Self {
        let available = std::thread::available_parallelism().unwrap_or(NonZeroUsize::MIN);
        Self::from_config(c, available)
    }

    /// `want` threads, capped at the budget.
    #[must_use]
    pub fn cap(&self, want: usize) -> usize {
        want.clamp(1, self.cores.get())
    }

    /// Raises the calling thread's niceness to the budget's, never lowering it. Call it on the
    /// main thread before any other thread starts; every thread created afterwards inherits it.
    ///
    /// # Errors
    ///
    /// The `getpriority` or `setpriority` error.
    pub fn lower_priority(&self) -> std::io::Result<i32> {
        let current = rustix::process::getpriority_process(None)?;
        if current >= self.nice {
            return Ok(current);
        }
        rustix::process::setpriority_process(None, self.nice)?;
        Ok(self.nice)
    }

    /// The multi-threaded runtime with one worker per budgeted core.
    ///
    /// # Errors
    ///
    /// The runtime's I/O error.
    pub fn runtime(&self) -> std::io::Result<tokio::runtime::Runtime> {
        tokio::runtime::Builder::new_multi_thread()
            .worker_threads(self.cores.get())
            .enable_all()
            .build()
    }
}

#[cfg(test)]
mod tests {
    use std::num::NonZeroUsize;

    use ot_engine_config::{CpuBudgetConfig, CpuConfig, CpuProfile};

    use super::CpuBudget;

    fn config(profile: CpuProfile) -> CpuConfig {
        CpuConfig {
            profile,
            server: CpuBudgetConfig {
                cores_share: 1.0,
                nice: 0,
                backfill_max_running: 0,
            },
            desktop: CpuBudgetConfig {
                cores_share: 0.5,
                nice: 10,
                backfill_max_running: 1,
            },
        }
    }

    fn cores(n: usize) -> NonZeroUsize {
        NonZeroUsize::new(n).unwrap()
    }

    #[test]
    fn the_server_profile_takes_every_core_at_normal_priority() {
        let b = CpuBudget::from_config(&config(CpuProfile::Server), cores(16));
        assert_eq!(
            (b.cores.get(), b.nice, b.backfill_max_running),
            (16, 0, None)
        );
    }

    #[test]
    fn the_desktop_profile_takes_half_the_cores_and_never_none() {
        let b = CpuBudget::from_config(&config(CpuProfile::Desktop), cores(16));
        assert_eq!((b.cores.get(), b.nice), (8, 10));
        assert_eq!(b.backfill_max_running, Some(cores(1)));
        assert_eq!(b.cap(4), 4);
        assert_eq!(b.cap(32), 8, "a configured pool is capped at the budget");
        let one = CpuBudget::from_config(&config(CpuProfile::Desktop), cores(1));
        assert_eq!(one.cores.get(), 1, "a one-core host still gets a thread");
    }

    #[test]
    fn the_desktop_profile_caps_the_workers_and_lowers_their_priority() {
        // On a thread of its own: niceness is per thread under Linux, so the test's harness
        // threads keep theirs and the runtime's threads inherit this one's. A test process
        // started at niceness 10 or more (`nice -n 19 cargo test`) cannot see the lowering,
        // only the inheritance; run the binary at normal priority to see both.
        let b = CpuBudget::from_config(&config(CpuProfile::Desktop), cores(4));
        let measured = std::thread::spawn(move || {
            let started_at = rustix::process::getpriority_process(None).unwrap();
            let nice = b.lower_priority().unwrap();
            let rt = b.runtime().unwrap();
            let (workers, worker_nice, blocking_nice) = rt.block_on(async {
                let worker =
                    tokio::spawn(async { rustix::process::getpriority_process(None).unwrap() });
                let blocking = tokio::task::spawn_blocking(|| {
                    rustix::process::getpriority_process(None).unwrap()
                });
                (
                    tokio::runtime::Handle::current().metrics().num_workers(),
                    worker.await.unwrap(),
                    blocking.await.unwrap(),
                )
            });
            (started_at, nice, workers, worker_nice, blocking_nice)
        })
        .join()
        .unwrap();
        let (started_at, nice, workers, worker_nice, blocking_nice) = measured;
        assert_eq!(workers, 2, "half of four cores");
        assert_eq!(nice, started_at.max(10));
        assert_eq!(worker_nice, nice, "a runtime worker inherits the niceness");
        assert_eq!(blocking_nice, nice, "a blocking-pool thread inherits it");
        assert_eq!(
            rustix::process::getpriority_process(None).unwrap(),
            started_at,
            "only the engine's threads were lowered"
        );
    }
}
