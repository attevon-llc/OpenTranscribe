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
