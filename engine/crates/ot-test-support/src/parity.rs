//! The report of a kernel parity leg, and the root of the model-parity reference outputs.

use std::ffi::OsString;
use std::path::PathBuf;

/// The home of the model-parity reference outputs: `$MODEL_PARITY_WORK`, else
/// `<workspace>/../benchmark/model_parity`. The scripts under `scripts/bench/model_parity` read
/// the same variable and folder. A test's own override variable (`OT_GLINER_REAL_DIR` and so on)
/// still wins over this.
#[must_use]
pub fn parity_root() -> PathBuf {
    parity_root_from(std::env::var_os("MODEL_PARITY_WORK"))
}

/// [`parity_root`] with the variable's value given, so a test needs no environment change.
#[must_use]
pub(crate) fn parity_root_from(variable: Option<OsString>) -> PathBuf {
    variable.map_or_else(
        || {
            PathBuf::from(concat!(
                env!("CARGO_MANIFEST_DIR"),
                "/../../../benchmark/model_parity"
            ))
        },
        PathBuf::from,
    )
}

/// Prints one line per row of a kernel parity leg (`rows` of `LegRow`: `kernel`, `case`,
/// `agreement`, `verdict`) and fails the test listing every row outside its tolerance.
///
/// A macro, not a function, because the row types live in the model crates this one must not
/// depend on; it reads the fields by name.
#[macro_export]
macro_rules! assert_rows_in_tolerance {
    ($rows:expr) => {{
        let rows = &$rows;
        assert!(!rows.is_empty(), "the leg ran no case");
        let mut failed = Vec::new();
        for row in rows {
            eprintln!(
                "{:<24} max_ulp {:?} gamma {} differing {} of {} rel_l2 {:.3e} max_abs {:.3e} {}  [{}]",
                row.kernel,
                row.agreement.max_ulp,
                row.agreement
                    .max_scaled_excess
                    .map_or_else(|| "-".to_owned(), |g| format!("{g:.3e}")),
                row.agreement.differing,
                row.agreement.n,
                row.agreement.rel_l2,
                row.agreement.max_abs,
                if row.verdict.is_ok() { "ok" } else { "FAILED" },
                row.case,
            );
            if !row.verdict.is_ok() {
                failed.push(format!(
                    "{} ({}): {:?}",
                    row.kernel, row.case, row.verdict.failures
                ));
            }
        }
        assert!(
            failed.is_empty(),
            "kernels outside their tolerance:\n{}",
            failed.join("\n")
        );
    }};
}

#[cfg(test)]
mod tests {
    use std::ffi::OsString;
    use std::path::{Path, PathBuf};

    use super::{parity_root, parity_root_from};

    #[test]
    fn the_variable_wins() {
        let root = parity_root_from(Some(OsString::from("/data/parity")));
        assert_eq!(root, Path::new("/data/parity"));
    }

    #[test]
    fn unset_it_is_the_benchmark_folder_beside_the_workspace() {
        let root = parity_root_from(None);
        let expected = PathBuf::from(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../../benchmark/model_parity"
        ));
        assert_eq!(root, expected);
        assert!(root.ends_with("benchmark/model_parity"));
    }

    #[test]
    fn the_public_helper_reads_the_environment() {
        assert_eq!(
            parity_root(),
            parity_root_from(std::env::var_os("MODEL_PARITY_WORK"))
        );
    }
}
