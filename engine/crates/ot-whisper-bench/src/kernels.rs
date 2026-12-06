//! `ot-whisper-bench kernels --all` (P1 of the kernel leg, WN plan sections 3.3 and 3.4): every
//! case of `ot_whisper::kernels::leg` on the device, judged with its tolerance from
//! `kernel_tolerances.toml`, written as one report. It is the same run as the env-gated
//! `tests/kernels_gpu.rs` of `ot-whisper`, as a document the leg keeps. Needs the bench built with
//! `--features kernels` (the embedded kernel artifacts); without them the load fails with
//! cudakit's typed "not compiled in" error.

use std::path::Path;

use ot_whisper::kernels::leg::{self, LegError, LegOracles, LegRow};
use ot_whisper::parity::{ParityError, ToleranceFile};
use serde::Serialize;

use crate::gpu::{GpuError, open_runtime};

/// The schema name of the report.
pub(crate) const KERNEL_LEG_SCHEMA: &str = "ot-wn-kernel-leg/v1";

/// The committed tolerance file, the default of `--tolerances`.
pub(crate) const COMMITTED_TOLERANCES: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../ot-whisper/tests/kernel_tolerances.toml"
);

/// A kernel leg that produced no report.
#[derive(Debug, thiserror::Error)]
pub(crate) enum KernelsError {
    /// The card guard refused or the runtime did not open.
    #[error(transparent)]
    Gpu(#[from] GpuError),
    /// The tolerance file is invalid.
    #[error(transparent)]
    Tolerances(#[from] ParityError),
    /// A case could not run.
    #[error(transparent)]
    Leg(#[from] LegError),
}

/// One case of the report.
#[derive(Debug, Serialize, PartialEq)]
pub(crate) struct Row {
    /// Entry point, the tolerance key.
    pub kernel: &'static str,
    /// What ran.
    pub case: String,
    /// Elements compared.
    pub n: usize,
    /// Largest FP16 step distance, when FP16.
    pub max_ulp: Option<u32>,
    /// Largest error beyond one step over the element's scale, when scaled.
    pub max_scaled_excess: Option<f64>,
    /// Elements that differ.
    pub differing: usize,
    /// Relative L2 error; `null` when not finite.
    pub rel_l2: Option<f64>,
    /// Largest absolute error; `null` when not finite.
    pub max_abs: Option<f64>,
    /// Whether every limit held.
    pub ok: bool,
    /// The limits exceeded.
    pub failures: Vec<String>,
}

/// The report.
#[derive(Debug, Serialize, PartialEq)]
pub(crate) struct Report {
    /// [`KERNEL_LEG_SCHEMA`].
    pub schema: &'static str,
    /// Cases outside their tolerance.
    pub failed: usize,
    /// Every case, in the leg's order.
    pub rows: Vec<Row>,
}

/// The report of `rows`.
#[must_use]
pub(crate) fn report(rows: &[LegRow]) -> Report {
    let finite = |v: f64| Some(v).filter(|v| v.is_finite());
    let rows: Vec<Row> = rows
        .iter()
        .map(|r| Row {
            kernel: r.kernel,
            case: r.case.clone(),
            n: r.agreement.n,
            max_ulp: r.agreement.max_ulp,
            max_scaled_excess: r.agreement.max_scaled_excess,
            differing: r.agreement.differing,
            rel_l2: finite(r.agreement.rel_l2),
            max_abs: finite(r.agreement.max_abs),
            ok: r.verdict.is_ok(),
            failures: r.verdict.failures.clone(),
        })
        .collect();
    Report {
        schema: KERNEL_LEG_SCHEMA,
        failed: rows.iter().filter(|r| !r.ok).count(),
        rows,
    }
}

/// Runs every case on ordinal 0 of the visible cards.
///
/// # Errors
///
/// [`KernelsError`]: a refused card, an invalid tolerance file, a case that could not run. A case
/// outside its tolerance is not an error; the report counts it.
pub(crate) fn run(tolerances: &Path) -> Result<Report, KernelsError> {
    let runtime = open_runtime()?;
    let tolerances = ToleranceFile::load(tolerances)?;
    let rows = leg::run(&runtime, &tolerances, &LegOracles::committed())?;
    Ok(report(&rows))
}

#[cfg(test)]
mod tests {
    use ot_whisper::parity::{Agreement, Verdict};

    use super::*;

    fn row(kernel: &'static str, failures: Vec<String>, rel_l2: f64) -> LegRow {
        LegRow {
            kernel,
            case: format!("{kernel} case"),
            agreement: Agreement {
                n: 10,
                max_ulp: Some(1),
                max_scaled_excess: None,
                differing: 2,
                rel_l2,
                max_abs: 0.5,
            },
            verdict: Verdict { failures },
        }
    }

    #[test]
    fn the_report_counts_failed_cases_and_writes_non_finite_as_null() {
        let doc = report(&[
            row("wgelu", vec![], 1e-3),
            row(
                "wdec_self_attn",
                vec!["max_ulp: 9 > 3".to_owned()],
                f64::INFINITY,
            ),
        ]);
        assert_eq!(doc.schema, KERNEL_LEG_SCHEMA);
        assert_eq!(doc.failed, 1);
        assert_eq!(doc.rows[0].rel_l2, Some(1e-3));
        assert!(doc.rows[0].ok);
        assert_eq!(doc.rows[1].rel_l2, None);
        assert!(!doc.rows[1].ok);
        let json = serde_json::to_value(&doc).map(|v| v["rows"][1]["failures"][0].clone());
        assert_eq!(json.ok(), Some(serde_json::json!("max_ulp: 9 > 3")));
    }
}
