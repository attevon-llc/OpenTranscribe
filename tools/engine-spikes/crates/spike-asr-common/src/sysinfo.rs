//! Process facts read from `/proc`: peak RSS and the shared libraries mapped right now (the
//! runtime-library list S3 and S5 need for the image plan).

use std::collections::BTreeSet;

/// Peak resident set size in KiB (`VmHWM`), when `/proc/self/status` is readable.
#[must_use]
pub fn peak_rss_kib() -> Option<u64> {
    parse_vm_hwm(&std::fs::read_to_string("/proc/self/status").ok()?)
}

/// Parses the `VmHWM` line of a `/proc/<pid>/status` text.
#[must_use]
pub fn parse_vm_hwm(status: &str) -> Option<u64> {
    status
        .lines()
        .find_map(|l| l.strip_prefix("VmHWM:"))
        .and_then(|rest| rest.split_whitespace().next())
        .and_then(|n| n.parse().ok())
}

/// Distinct shared-object paths in a `/proc/<pid>/maps` text, sorted.
#[must_use]
pub fn mapped_libraries(maps: &str) -> Vec<String> {
    let set: BTreeSet<&str> = maps
        .lines()
        .filter_map(|l| l.split_whitespace().nth(5))
        .filter(|path| path.contains(".so"))
        .collect();
    set.into_iter().map(str::to_owned).collect()
}

/// Cumulative user plus system CPU ticks from a `/proc/<pid>/task/<tid>/stat` line, which has the
/// command in parentheses (it may contain spaces) before the numeric fields.
#[must_use]
pub fn parse_stat_cpu_ticks(stat: &str) -> Option<u64> {
    let after_comm = stat.rsplit_once(')')?.1;
    let fields: Vec<&str> = after_comm.split_whitespace().collect();
    // after the comm: state is field 3, utime and stime are fields 14 and 15
    let utime: u64 = fields.get(11)?.parse().ok()?;
    let stime: u64 = fields.get(12)?.parse().ok()?;
    Some(utime + stime)
}

/// Linux `USER_HZ`: the unit of `/proc` CPU ticks, 100 on every mainstream architecture.
pub const CLOCK_TICKS_PER_S: f64 = 100.0;

/// CPU seconds this process's threads have used, summed over threads whose name starts with
/// `prefix` (threads named by `std::thread::Builder::name`, e.g. scriptrs' scheduler workers).
#[must_use]
pub fn thread_cpu_seconds(prefix: &str) -> f64 {
    let Ok(tasks) = std::fs::read_dir("/proc/self/task") else {
        return 0.0;
    };
    let ticks: u64 = tasks
        .filter_map(Result::ok)
        .filter_map(|t| {
            let name = std::fs::read_to_string(t.path().join("comm")).ok()?;
            if !name.trim().starts_with(prefix) {
                return None;
            }
            parse_stat_cpu_ticks(&std::fs::read_to_string(t.path().join("stat")).ok()?)
        })
        .sum();
    ticks as f64 / CLOCK_TICKS_PER_S
}

/// CPU seconds the calling thread has used so far.
#[must_use]
pub fn current_thread_cpu_seconds() -> f64 {
    std::fs::read_to_string("/proc/thread-self/stat")
        .ok()
        .and_then(|s| parse_stat_cpu_ticks(&s))
        .map_or(0.0, |t| t as f64 / CLOCK_TICKS_PER_S)
}

/// Libraries mapped into this process now.
#[must_use]
pub fn mapped_libraries_now() -> Vec<String> {
    std::fs::read_to_string("/proc/self/maps")
        .map(|m| mapped_libraries(&m))
        .unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn vm_hwm_is_read_from_the_status_text() {
        let status = "Name:\tx\nVmHWM:\t  123456 kB\nVmRSS:\t 100 kB\n";
        assert_eq!(parse_vm_hwm(status), Some(123_456));
        assert_eq!(parse_vm_hwm("Name:\tx\n"), None);
    }

    #[test]
    fn stat_ticks_survive_a_command_with_spaces_and_parentheses() {
        let line = "42 (scriptrs (sched) x) S 1 2 3 4 5 6 7 8 9 10 250 50 0 0 20 0 1 0 100 0 0";
        assert_eq!(parse_stat_cpu_ticks(line), Some(300));
        assert_eq!(parse_stat_cpu_ticks("garbage"), None);
    }

    #[test]
    fn this_threads_cpu_time_is_readable_and_grows_with_work() {
        let before = current_thread_cpu_seconds();
        let started = std::time::Instant::now();
        let mut x = 0u64;
        while current_thread_cpu_seconds() <= before && started.elapsed().as_secs() < 5 {
            for i in 0..1_000_000u64 {
                x = x.wrapping_add(i ^ (x >> 3));
            }
        }
        assert!(x != 1);
        assert!(current_thread_cpu_seconds() > before);
    }

    #[test]
    fn maps_text_yields_unique_sorted_shared_objects() {
        let maps = "\
7f00-7f10 r-xp 00000000 08:01 1 /usr/lib/libcublas.so.12.4
7f10-7f20 r--p 00010000 08:01 1 /usr/lib/libcublas.so.12.4
7f30-7f40 r-xp 00000000 08:01 2 /usr/lib/libcublasLt.so.12
7f50-7f60 rw-p 00000000 00:00 0
7f70-7f80 r-xp 00000000 08:01 3 /home/x/bin/spike
";
        assert_eq!(
            mapped_libraries(maps),
            vec!["/usr/lib/libcublas.so.12.4", "/usr/lib/libcublasLt.so.12"]
        );
    }
}
