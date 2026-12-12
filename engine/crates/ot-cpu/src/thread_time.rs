//! The CPU time of the calling thread: clock_gettime(2) with `CLOCK_THREAD_CPUTIME_ID`, through
//! rustix's safe wrapper. A stage that records it beside its wall time shows when it waited for a
//! CPU (wall far above CPU) rather than computed.
//!
//! Docs: <https://man7.org/linux/man-pages/man2/clock_gettime.2.html>,
//! <https://docs.rs/rustix/1.1.6/rustix/time/fn.clock_gettime.html>.

use std::time::Duration;

use rustix::time::{ClockId, clock_gettime};

/// CPU time the calling thread has consumed since it started.
#[must_use]
pub fn thread_cpu_time() -> Duration {
    let t = clock_gettime(ClockId::ThreadCPUTime);
    Duration::new(
        u64::try_from(t.tv_sec).unwrap_or(0),
        u32::try_from(t.tv_nsec).unwrap_or(0),
    )
}

#[cfg(test)]
mod tests {
    use super::thread_cpu_time;

    #[test]
    fn the_clock_counts_this_threads_work_and_not_its_sleep() {
        let start = thread_cpu_time();
        std::thread::sleep(std::time::Duration::from_millis(30));
        let slept = thread_cpu_time() - start;
        let mut x = 0u64;
        let busy_from = thread_cpu_time();
        let wall = std::time::Instant::now();
        while wall.elapsed() < std::time::Duration::from_millis(30) {
            x = std::hint::black_box(x.wrapping_add(1));
        }
        let busy = thread_cpu_time() - busy_from;
        assert!(
            slept < std::time::Duration::from_millis(15),
            "sleep counted {slept:?}"
        );
        assert!(
            busy > std::time::Duration::from_millis(1),
            "work counted {busy:?}"
        );
    }
}
