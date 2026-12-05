//! Kernel parity on the device (P1, WN plan section 3.3): every kernel against its oracle, judged
//! with its tolerance from `tests/kernel_tolerances.toml`.
//!
//! The coordinator's kernel leg runs these through `tests/kernels_gpu.rs` (and the bench's
//! `kernels` subcommand may call [`run`]); lanes never do, because they run no GPU. Each area's
//! cases live beside its launchers' lane: [`gelu_rows`] here for `wgelu`, more as areas land.

use std::path::{Path, PathBuf};

use half::f16;

use super::WhisperRuntime;
use super::enc::Gelu;
use crate::parity::{Agreement, ParityError, ToleranceFile, Verdict, compare_f16};

/// One kernel case on the device against its oracle.
#[derive(Debug, Clone)]
pub struct LegRow {
    /// The kernel's entry point, which is also its key in the tolerance file.
    pub kernel: &'static str,
    /// What was run: shape, inputs, oracle.
    pub case: String,
    /// The comparison with the oracle.
    pub agreement: Agreement,
    /// The tolerance's verdict on it.
    pub verdict: Verdict,
}

/// Why a leg could not produce a row.
#[derive(Debug, thiserror::Error)]
pub enum LegError {
    /// The driver, a load or a launch failed.
    #[error(transparent)]
    Cuda(#[from] cudakit::Error),
    /// A driver call outside cudakit's wrappers failed.
    #[error(transparent)]
    Driver(#[from] cudakit::cudarc::driver::DriverError),
    /// The comparison or the tolerance lookup failed.
    #[error(transparent)]
    Parity(#[from] ParityError),
    /// An oracle file is missing or malformed.
    #[error("oracle {path}: {reason}")]
    Oracle {
        /// The file.
        path: PathBuf,
        /// What is wrong, and how to make it.
        reason: String,
    },
}

/// The oracle files a leg reads; see each field for the script that writes it.
#[derive(Debug, Clone)]
pub struct LegOracles {
    /// PyTorch's CUDA GELU of every FP16 bit pattern, 65,536 little-endian `u16`
    /// (`scripts/wn_oracle/oracle_gelu_table.py`).
    pub gelu_table: PathBuf,
}

impl LegOracles {
    /// The committed fixtures of this crate (`tests/fixtures/`).
    pub fn committed() -> Self {
        let fixtures = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures");
        Self {
            gelu_table: fixtures.join("gelu/gelu_f16.bin"),
        }
    }
}

/// Every case of every area that has kernels.
///
/// # Errors
///
/// The first [`LegError`]; a row outside its tolerance is not an error, its verdict says so.
pub fn run(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
    oracles: &LegOracles,
) -> Result<Vec<LegRow>, LegError> {
    gelu_rows(runtime, tolerances, &oracles.gelu_table)
}

/// Judges `agreement` with the tolerance of `kernel`.
pub(crate) fn judge(
    kernel: &'static str,
    case: String,
    agreement: Agreement,
    tolerances: &ToleranceFile,
) -> Result<LegRow, LegError> {
    let verdict = tolerances.tolerance_for(kernel)?.check(&agreement);
    Ok(LegRow {
        kernel,
        case,
        agreement,
        verdict,
    })
}

/// `wgelu_erf` over all 65,536 FP16 inputs against PyTorch's table (WN plan section 5.2, step 2).
///
/// NaN inputs must give NaN; they are compared by NaN-ness, not bits, since both sides only
/// promise a NaN. Every other input is compared bit for bit under the kernel's tolerance.
///
/// # Errors
///
/// [`LegError::Oracle`] when the table is missing or not 128 KiB; a device error.
pub fn gelu_rows(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
    table: &Path,
) -> Result<Vec<LegRow>, LegError> {
    let expected = read_table(table)?;
    let gelu = Gelu::load(runtime)?;
    let stream = runtime.stream();
    let inputs: Vec<u16> = (0..=u16::MAX).collect();
    let mut x = stream.clone_htod(&inputs)?;
    gelu.launch(stream, &mut x.as_view_mut())?;
    let got = stream.clone_dtoh(&x)?;
    let (mut actual, mut oracle, mut nan_mismatches) = (Vec::new(), Vec::new(), 0usize);
    for ((input, ours), theirs) in inputs.iter().zip(&got).zip(&expected) {
        let (ours, theirs) = (f16::from_bits(*ours), f16::from_bits(*theirs));
        if f16::from_bits(*input).is_nan() {
            nan_mismatches += usize::from(!(ours.is_nan() && theirs.is_nan()));
        } else {
            actual.push(ours);
            oracle.push(theirs);
        }
    }
    let mut row = judge(
        "wgelu_erf",
        format!("all 65,536 FP16 inputs against {}", table.display()),
        compare_f16(&actual, &oracle)?,
        tolerances,
    )?;
    if nan_mismatches > 0 {
        row.verdict.failures.push(format!(
            "{nan_mismatches} NaN inputs without a NaN on both sides"
        ));
    }
    Ok(vec![row])
}

/// The 65,536-entry FP16 table at `path`.
fn read_table(path: &Path) -> Result<Vec<u16>, LegError> {
    let oracle = |reason: String| LegError::Oracle {
        path: path.to_owned(),
        reason,
    };
    let bytes = std::fs::read(path).map_err(|error| {
        oracle(format!(
            "{error}; write it on a GPU with scripts/wn_oracle/oracle_gelu_table.py --out {}",
            path.parent()
                .map_or_else(String::new, |dir| dir.display().to_string())
        ))
    })?;
    if bytes.len() != 2 * 65_536 {
        return Err(oracle(format!("{} bytes, expected 131072", bytes.len())));
    }
    Ok(bytes
        .chunks_exact(2)
        .map(|pair| u16::from_le_bytes([pair[0], pair[1]]))
        .collect())
}
