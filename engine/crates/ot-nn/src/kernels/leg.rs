//! Kernel parity on the device (the E-1 leg of the GPU test run): every `nn` kernel, and the reused
//! Whisper kernels at the encoders' parameters, against their host references, judged with
//! `tests/kernel_tolerances.toml` through `ot_whisper::parity`.
//!
//! The leg runs these through `ot-nn-bench kernels` or `tests/kernels_gpu.rs`; lanes never do,
//! because they run no GPU. The row type, errors and judging helpers are `ot-whisper`'s leg's
//! ([`ot_whisper::kernels::leg`]), so a row means the same in both legs. Each area's cases are in
//! their own file.

pub mod attn;
pub mod conv;
pub mod embed;
pub mod fp32;
pub mod head;
pub mod lstm;
pub mod pool;
pub mod relattn;
pub mod shared;
pub mod span;

use std::path::Path;

use ot_whisper::kernels::leg::{LegError, LegRow};
use ot_whisper::parity::ToleranceFile;

use super::NnRuntime;

/// The tolerances a leg judges with: this crate's for the `nn` kernels, and `ot-whisper`'s own
/// for the reused Whisper kernels, so a shared kernel has one limit wherever it runs.
#[derive(Debug, Clone)]
pub struct LegTolerances {
    /// `ot-nn/tests/kernel_tolerances.toml`.
    pub nn: ToleranceFile,
    /// `ot-whisper/tests/kernel_tolerances.toml`.
    pub whisper: ToleranceFile,
}

impl LegTolerances {
    /// The committed files of both crates (paths inside the workspace checkout).
    ///
    /// # Errors
    ///
    /// [`LegError::Parity`] when a file cannot be read or is invalid.
    pub fn committed() -> Result<Self, LegError> {
        let crates = Path::new(env!("CARGO_MANIFEST_DIR"));
        Ok(Self {
            nn: ToleranceFile::load(&crates.join("tests/kernel_tolerances.toml"))?,
            whisper: ToleranceFile::load(
                &crates.join("../ot-whisper/tests/kernel_tolerances.toml"),
            )?,
        })
    }
}

/// A group of leg cases: the reused Whisper areas, or one `nn` area.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Area {
    /// `wenc_layernorm` and `wattn_enc_flash_f16` through the `nn` runtime.
    Shared,
    /// `nembed`.
    Embed,
    /// `nattn`: the length-masked flash entries, MPNet's relative bias, DeBERTa-v2's
    /// disentangled terms and their unfused path.
    Attn,
    /// `nconv`.
    Conv,
    /// `npool`.
    Pool,
    /// `nhead`.
    Head,
    /// `nlstm`: the recurrence and the bidirectional layer around it.
    Lstm,
    /// `nspan`: GLiNER's gathers and span sum.
    Span,
    /// The FP32 mode: the FP32 entries of `nembed`, `nattn` and `nspan`, the unfused DeBERTa
    /// path with FP32 operands, and `nf32`.
    F32,
}

impl Area {
    /// Every group, in leg order.
    pub const ALL: [Self; 9] = [
        Self::Shared,
        Self::Embed,
        Self::Attn,
        Self::Conv,
        Self::Pool,
        Self::Head,
        Self::Lstm,
        Self::Span,
        Self::F32,
    ];
}

/// Every case of `areas`, in order.
///
/// # Errors
///
/// The first [`LegError`]; a row outside its tolerance is not an error, its verdict says so.
pub fn run_areas(
    runtime: &NnRuntime,
    tolerances: &LegTolerances,
    areas: &[Area],
) -> Result<Vec<LegRow>, LegError> {
    let mut rows = Vec::new();
    for area in areas {
        rows.extend(match area {
            Area::Shared => shared::rows(runtime, &tolerances.whisper)?,
            Area::Embed => embed::rows(runtime, &tolerances.nn)?,
            Area::Attn => {
                let mut rows = attn::rows(runtime, &tolerances.nn)?;
                rows.extend(relattn::relbias_rows(runtime, &tolerances.nn)?);
                rows.extend(relattn::deberta_rel_rows(runtime, &tolerances.nn)?);
                rows.extend(relattn::deberta_unfused_rows(runtime, &tolerances.nn)?);
                rows
            }
            Area::Conv => conv::rows(runtime, &tolerances.nn)?,
            Area::Pool => pool::rows(runtime, &tolerances.nn)?,
            Area::Head => head::rows(runtime, &tolerances.nn)?,
            Area::Lstm => lstm::rows(runtime, &tolerances.nn)?,
            Area::Span => span::rows(runtime, &tolerances.nn)?,
            Area::F32 => fp32::rows(runtime, &tolerances.nn)?,
        });
    }
    Ok(rows)
}

/// Every case of every area.
///
/// # Errors
///
/// As [`run_areas`].
pub fn run(runtime: &NnRuntime, tolerances: &LegTolerances) -> Result<Vec<LegRow>, LegError> {
    run_areas(runtime, tolerances, &Area::ALL)
}
