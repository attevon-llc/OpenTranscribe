//! The report of a kernel parity leg.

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
