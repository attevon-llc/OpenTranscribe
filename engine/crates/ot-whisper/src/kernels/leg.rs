//! Kernel parity on the device (P1): every kernel against its oracle, judged
//! with its tolerance from `tests/kernel_tolerances.toml`.
//!
//! The GPU test run drives these through `tests/kernels_gpu.rs` (and the bench's
//! `kernels` subcommand may call [`run`]); CPU-only tests never do, because they have no GPU. Each area's
//! cases are in their own file: [`enc`] for `wenc` and `wgelu`, [`attn`] for `wattn`, [`dec`]
//! for `wdec`, [`mel`] for `wmel`, [`search`] for `wsearch` (the recorded CTranslate2 runs
//! replayed on the device, [`goldens`], [`lane_image`]) and [`align`] for `walign` and
//! `wsearch_token_prob`.

pub mod align;
pub mod attn;
pub mod dec;
pub mod enc;
pub mod goldens;
pub mod lane_image;
pub mod mel;
pub mod search;

use std::path::{Path, PathBuf};
use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream};
use half::f16;

use super::WhisperRuntime;
use crate::parity::{Agreement, ParityError, Scale, ToleranceFile, Verdict, compare_f16};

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
    /// The log-mel front end refused a batch.
    #[error(transparent)]
    Mel(#[from] crate::mel::MelError),
    /// The comparison or the tolerance lookup failed.
    #[error(transparent)]
    Parity(#[from] ParityError),
    /// A device path built on the kernels (the unfused attention) failed.
    #[error(transparent)]
    Device(#[from] crate::cuda::DeviceError),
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
    /// (`scripts/bench/wn_oracle/oracle_gelu_table.py`).
    pub gelu_table: PathBuf,
    /// The log-mel fixture directory: its s16 clips are the `wmel` cases' input
    /// (`scripts/bench/wn_oracle/oracle_mel.py`).
    pub mel: PathBuf,
    /// Recorded CTranslate2 4.8.4 search runs (`scripts/bench/wn_oracle/search_semantics_ct2.py`).
    pub search_goldens: PathBuf,
}

impl LegOracles {
    /// The committed fixtures of this crate (`tests/fixtures/`).
    pub fn committed() -> Self {
        let fixtures = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures");
        Self {
            gelu_table: fixtures.join("gelu/gelu_f16.bin"),
            mel: fixtures.join("mel"),
            search_goldens: fixtures.join("ct2_search.json"),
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
    let mut rows = enc::gelu_rows(runtime, tolerances, &oracles.gelu_table)?;
    rows.extend(enc::rows(runtime, tolerances)?);
    rows.extend(attn::rows(runtime, tolerances)?);
    rows.extend(attn::unfused_rows(runtime, tolerances)?);
    rows.extend(dec::rows(runtime, tolerances)?);
    rows.extend(mel::rows(runtime, tolerances, &oracles.mel)?);
    rows.extend(search::rows(runtime, tolerances, &oracles.search_goldens)?);
    rows.extend(align::rows(runtime, tolerances)?);
    Ok(rows)
}

/// Judges `agreement` with the tolerance of `kernel`.
///
/// # Errors
///
/// [`LegError::Parity`] when `kernel` has no entry in the tolerance file.
pub fn judge(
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

/// Each value's magnitude as its own scale: the scale of a sum of positive terms, such as a
/// softmax probability, where no cancellation can make the value smaller than its terms.
pub(crate) fn magnitudes(values: &[f32]) -> Vec<f64> {
    values.iter().map(|v| f64::from(v.abs())).collect()
}

/// Judges FP16 device output against an FP32 reference rounded to FP16, each element's error
/// scaled by `scale` (an accumulating kernel's per-element scale from `reference::scale`, or
/// [`Scale::Plain`] for kernels judged in plain ulp).
///
/// # Errors
///
/// [`LegError::Parity`] for mismatched lengths or a kernel without a tolerance.
pub fn judge_f16(
    kernel: &'static str,
    case: String,
    (device, reference): (&[u16], &[f32]),
    scale: Scale<'_>,
    tolerances: &ToleranceFile,
) -> Result<LegRow, LegError> {
    let actual: Vec<f16> = device.iter().map(|bits| f16::from_bits(*bits)).collect();
    let expected: Vec<f16> = reference.iter().map(|v| f16::from_f32(*v)).collect();
    judge(
        kernel,
        case,
        compare_f16(&actual, &expected, scale)?,
        tolerances,
    )
}

/// Deterministic FP16 values (held in `f32`) in about `[offset - scale, offset + scale)`:
/// a low-discrepancy sequence through `sin`, so every case is reproducible run to run.
pub fn fp16_values(len: usize, seed: u32, scale: f32, offset: f32) -> Vec<f32> {
    let step = 0.618_034 * (seed as f32 + 1.0);
    (0..len)
        .map(|i| {
            let t = (i % 65_521) as f32 * step + seed as f32;
            f16::from_f32(offset + scale * (t.sin() * 1.7).sin()).to_f32()
        })
        .collect()
}

/// FP16 bits of FP32 values that are already FP16.
pub fn bits(values: &[f32]) -> Vec<u16> {
    values.iter().map(|v| f16::from_f32(*v).to_bits()).collect()
}

/// Uploads FP16 values as bits.
///
/// # Errors
///
/// The driver's error when the copy fails.
pub fn upload(stream: &Arc<CudaStream>, values: &[f32]) -> Result<CudaSlice<u16>, LegError> {
    Ok(stream.clone_htod(&bits(values))?)
}
