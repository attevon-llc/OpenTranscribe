//! The CPU budget (`[cpu]`): how many of the machine's cores the engine's own threads use and at
//! which priority, so a laptop or desktop running the engine is not pegged.
//!
//! - **Threads.** `cores` is `cpu.<profile>.cores_share` of the cores the process may run on
//!   (`std::thread::available_parallelism`, which honours the cgroup CPU quota and the affinity
//!   mask), at least one. It sizes the async runtime's workers
//!   (`tokio::runtime::Builder::worker_threads`), sizes the one compute pool every CPU model runs
//!   on (`CpuBudget::pool`: Whisper, the text encoders, the gender classifier) and caps the
//!   `Text` CPU pool of spaCy and the PII analyzer (`text.cpu_threads`).
//! - **One compute pool.** A model given a pool of its own would take the whole budget again
//!   beside every other model's; with one rayon pool the models' work queues on the same
//!   `cores` threads (rayon's work stealing runs a call made from inside the pool, so a model
//!   calling into it from a pool thread cannot deadlock it).
//! - **Priority.** [`CpuBudget::lower_priority`] raises the calling thread's niceness to
//!   `cpu.<profile>.nice` before the runtime starts. Under Linux/NPTL the nice value is a
//!   per-thread attribute that a new thread inherits from the one creating it (setpriority(2),
//!   NOTES), so every runtime worker, blocking-pool thread and model thread spawned after it
//!   runs at that niceness. It never lowers a niceness the process started with (that would need
//!   `CAP_SYS_NICE`, which the container drops).
//! - **The VAD's own threads.** The Silero scan is on every transcription job's critical path
//!   (Whisper's windows wait for it) yet small, about 5 CPU-seconds per audio hour. On the one
//!   pool at a raised niceness it waited for a CPU under host load: 22.9 s of wall for 1.5 s of
//!   work on a 17.5-minute file at load 45 to 69 (`docs/results/benchmarks/v080/gpum/README.md`).
//!   [`VadThreads`] are two small pools of its own, a driver that runs each push's recurrence
//!   and an encoder for its passes, which [`reserve_vad_threads`] builds before
//!   [`CpuBudget::lower_priority`], so they keep the niceness the process started with (a thread
//!   inherits its creator's, setpriority(2)). They cannot be raised above that: an engine started
//!   under an outer `nice` keeps it (raising needs `CAP_SYS_NICE`). Their niceness and affinity
//!   are exported (`ot_engine_vad_thread_nice`, `ot_engine_vad_thread_cpus`), and every batch
//!   scan's busy and CPU seconds (`ot_engine_vad_busy_seconds`, `ot_engine_vad_cpu_seconds`).
//! - **Background work.** `backfill_max_running` caps the backfill calls each `Text` role runs at
//!   once, always; without it backfill is throttled only while audio work is in flight.
//!
//! Docs: <https://docs.rs/tokio/1.54.1/tokio/runtime/struct.Builder.html#method.worker_threads>,
//! <https://docs.rs/rayon/1.12.0/rayon/struct.ThreadPool.html>,
//! <https://docs.rs/rayon/1.12.0/rayon/struct.ThreadPoolBuilder.html#method.build>,
//! <https://doc.rust-lang.org/std/thread/fn.available_parallelism.html>,
//! <https://docs.rs/rustix/1.1.6/rustix/process/fn.setpriority_process.html>,
//! <https://man7.org/linux/man-pages/man2/setpriority.2.html>.

use std::num::NonZeroUsize;
use std::sync::{Arc, Mutex, PoisonError};

use ot_cpu::{Compute, CpuError};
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
    pub(crate) fn from_config(c: &CpuConfig, available: NonZeroUsize) -> Self {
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
    pub(crate) fn for_this_host(c: &CpuConfig) -> Self {
        let available = std::thread::available_parallelism().unwrap_or(NonZeroUsize::MIN);
        Self::from_config(c, available)
    }

    /// `want` threads, capped at the budget.
    #[must_use]
    pub(crate) fn cap(&self, want: usize) -> usize {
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

    /// The compute pool of every CPU model: one thread per budgeted core. Build it once, after
    /// [`Self::lower_priority`]: its threads are created by the calling thread and inherit its
    /// niceness.
    ///
    /// # Errors
    ///
    /// [`CpuError::Pool`] when the operating system refuses a thread.
    pub(crate) fn pool(&self) -> Result<Arc<Compute>, CpuError> {
        Compute::new(self.cores.get()).map(Arc::new)
    }

    /// The VAD's own pools ([`VadThreads`]), at the calling thread's niceness: build them before
    /// [`Self::lower_priority`] ([`reserve_vad_threads`]).
    ///
    /// # Errors
    ///
    /// [`CpuError::Pool`] when the operating system refuses a thread.
    pub(crate) fn vad_threads(&self) -> Result<VadThreads, CpuError> {
        let driver = Compute::new(VAD_DRIVER_THREADS)?;
        let encode = Compute::new(self.cap(VAD_ENCODE_THREADS))?;
        // The pools' threads inherit this thread's niceness and affinity.
        let nice = rustix::process::getpriority_process(None).unwrap_or(0);
        let cpus = rustix::thread::sched_getaffinity(None).map_or(0, |set| set.count());
        Ok(VadThreads {
            driver: Arc::new(driver),
            encode: Arc::new(encode),
            nice,
            cpus,
        })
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

/// Scans the VAD runs at once on its driver: a third waits for a free driver thread, for one
/// push (a block of at most 65 s of audio), never for a whole scan.
pub(crate) const VAD_DRIVER_THREADS: usize = 2;

/// Threads that encode the VAD's passes, capped at the budget; two keep up with one driver.
pub(crate) const VAD_ENCODE_THREADS: usize = 2;

/// The VAD's own pools and the niceness and affinity their threads were created with.
#[derive(Debug, Clone)]
pub struct VadThreads {
    /// Runs each push's recurrence (`SileroV6::driven_by`).
    pub driver: Arc<Compute>,
    /// Encodes each push's passes (`SileroV6::on_pool`).
    pub encode: Arc<Compute>,
    /// Their niceness.
    pub nice: i32,
    /// CPUs in their affinity mask; 0 when it could not be read.
    pub cpus: u32,
}

/// The pools [`reserve_vad_threads`] built, until [`take_vad_threads`] takes them.
static RESERVED: Mutex<Option<VadThreads>> = Mutex::new(None);

/// Builds the VAD's pools now, on the calling thread, at its niceness, for the server to take
/// when it binds. Call it before [`CpuBudget::lower_priority`].
///
/// # Errors
///
/// [`CpuError::Pool`] when the operating system refuses a thread.
pub fn reserve_vad_threads(budget: &CpuBudget) -> Result<(), CpuError> {
    let threads = budget.vad_threads()?;
    *RESERVED.lock().unwrap_or_else(PoisonError::into_inner) = Some(threads);
    Ok(())
}

/// The reserved pools, once; `None` when nothing reserved them (a test binding a server without
/// the CLI's runtime), and the caller builds them at its own niceness.
pub(crate) fn take_vad_threads() -> Option<VadThreads> {
    RESERVED
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .take()
}

#[cfg(test)]
mod tests {
    use std::num::NonZeroUsize;

    use ot_engine_config::{CpuBudgetConfig, CpuConfig, CpuProfile};

    use super::{CpuBudget, VAD_DRIVER_THREADS, VAD_ENCODE_THREADS};
    use ot_cpu::Compute;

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
    fn the_compute_pool_has_a_thread_per_budgeted_core_at_the_budgets_niceness() {
        // On a thread of its own, as below: the pool's threads inherit the niceness of the
        // thread that builds it, after `lower_priority`.
        let b = CpuBudget::from_config(&config(CpuProfile::Desktop), cores(8));
        let (nice, threads, pool_nice) = std::thread::spawn(move || {
            let nice = b.lower_priority().unwrap();
            let pool = b.pool().unwrap();
            let pool_nice = pool
                .collect(pool.threads(), |_| {
                    Ok(rustix::process::getpriority_process(None).unwrap())
                })
                .unwrap();
            (nice, pool.threads(), pool_nice)
        })
        .join()
        .unwrap();
        assert_eq!(threads, 4, "half of eight cores");
        assert!(
            pool_nice.iter().all(|n| *n == nice),
            "{pool_nice:?} vs {nice}"
        );
    }

    #[test]
    fn the_vad_threads_keep_the_niceness_from_before_the_budget_lowered_it() {
        // On a thread of its own, as above. Built before the lowering, the VAD's pools stay at
        // the starting niceness while the pool built after it is lowered.
        let b = CpuBudget::from_config(&config(CpuProfile::Desktop), cores(4));
        let (started_at, vad, driver_nice, encode_nice, pool_nice) =
            std::thread::spawn(move || {
                let started_at = rustix::process::getpriority_process(None).unwrap();
                let vad = b.vad_threads().unwrap();
                b.lower_priority().unwrap();
                let pool = b.pool().unwrap();
                let niceness = |c: &Compute| {
                    c.collect(c.threads(), |_| {
                        Ok(rustix::process::getpriority_process(None).unwrap())
                    })
                    .unwrap()
                };
                let (d, e, p) = (
                    niceness(&vad.driver),
                    niceness(&vad.encode),
                    niceness(&pool),
                );
                (started_at, vad, d, e, p)
            })
            .join()
            .unwrap();
        assert_eq!(vad.nice, started_at);
        assert!(
            driver_nice.iter().all(|n| *n == started_at),
            "{driver_nice:?}"
        );
        assert!(
            encode_nice.iter().all(|n| *n == started_at),
            "{encode_nice:?}"
        );
        assert_eq!(vad.driver.threads(), VAD_DRIVER_THREADS);
        assert_eq!(vad.encode.threads(), VAD_ENCODE_THREADS);
        assert!(vad.cpus >= 1, "the affinity mask was not read");
        if started_at < 10 {
            assert!(pool_nice.iter().all(|n| *n == 10), "{pool_nice:?}");
        }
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
