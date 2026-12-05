//! Host-to-device and device-to-host copy throughput for the three host buffer kinds the CUDA
//! Programming Guide distinguishes: pageable, page-locked, and page-locked write-combined
//! (`cuMemHostAlloc` with `CU_MEMHOSTALLOC_WRITECOMBINED`).

use std::sync::Arc;
use std::time::Instant;

use anyhow::Result;
use cudakit::cudarc::driver::{CudaContext, CudaStream, sys};
use serde::Serialize;

/// Kind of host buffer.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum HostKind {
    /// Ordinary `Vec<u8>`.
    Pageable,
    /// Page-locked.
    Pinned,
    /// Page-locked and write-combined.
    PinnedWriteCombined,
}

/// One measured cell.
#[derive(Debug, Clone, Serialize)]
pub struct Cell {
    /// Host buffer kind.
    pub kind: HostKind,
    /// `h2d` or `d2h`.
    pub direction: &'static str,
    /// Bytes per copy.
    pub bytes: usize,
    /// Copies timed.
    pub copies: usize,
    /// Mean microseconds per copy.
    pub us_per_copy: f64,
    /// Decimal GB per second.
    pub gb_per_s: f64,
}

fn cell(
    kind: HostKind,
    direction: &'static str,
    bytes: usize,
    copies: usize,
    seconds: f64,
) -> Cell {
    Cell {
        kind,
        direction,
        bytes,
        copies,
        us_per_copy: seconds * 1e6 / copies as f64,
        gb_per_s: (bytes * copies) as f64 / seconds / 1e9,
    }
}

/// Allocates page-locked memory with `flags` and zero-fills it.
#[expect(
    unsafe_code,
    reason = "cuMemHostAlloc returns uninitialised memory; zeroed before use"
)]
fn pinned(
    ctx: &Arc<CudaContext>,
    bytes: usize,
    flags: u32,
) -> Result<cudakit::cudarc::driver::PinnedHostSlice<u8>> {
    // SAFETY: the allocation is uninitialised; it is zero-filled below before any copy reads it.
    let mut buffer = unsafe { ctx.alloc_pinned_with_flags::<u8>(bytes, flags)? };
    buffer.as_mut_slice()?.fill(0);
    Ok(buffer)
}

/// Times `copies` copies of `bytes` in both directions for every host kind.
///
/// # Errors
/// CUDA failure.
pub fn measure(
    ctx: &Arc<CudaContext>,
    stream: &Arc<CudaStream>,
    bytes: usize,
    copies: usize,
) -> Result<Vec<Cell>> {
    let mut device = stream.alloc_zeros::<u8>(bytes)?;
    let mut out = Vec::new();

    let mut pageable = vec![0u8; bytes];
    let warm = |stream: &Arc<CudaStream>| stream.synchronize();
    stream.memcpy_htod(&pageable, &mut device)?;
    warm(stream)?;
    let t = Instant::now();
    for _ in 0..copies {
        stream.memcpy_htod(&pageable, &mut device)?;
    }
    stream.synchronize()?;
    out.push(cell(
        HostKind::Pageable,
        "h2d",
        bytes,
        copies,
        t.elapsed().as_secs_f64(),
    ));
    let t = Instant::now();
    for _ in 0..copies {
        stream.memcpy_dtoh(&device, &mut pageable)?;
    }
    stream.synchronize()?;
    out.push(cell(
        HostKind::Pageable,
        "d2h",
        bytes,
        copies,
        t.elapsed().as_secs_f64(),
    ));

    for (kind, flags) in [
        (HostKind::Pinned, 0),
        (
            HostKind::PinnedWriteCombined,
            sys::CU_MEMHOSTALLOC_WRITECOMBINED,
        ),
    ] {
        let mut host = pinned(ctx, bytes, flags)?;
        stream.memcpy_htod(&host, &mut device)?;
        warm(stream)?;
        let t = Instant::now();
        for _ in 0..copies {
            stream.memcpy_htod(&host, &mut device)?;
        }
        stream.synchronize()?;
        out.push(cell(kind, "h2d", bytes, copies, t.elapsed().as_secs_f64()));
        // device-to-host into write-combined memory is documented as slow to read back and is
        // not a path the engine uses, so only plain pinned is timed in that direction
        if kind == HostKind::Pinned {
            let t = Instant::now();
            for _ in 0..copies {
                stream.memcpy_dtoh(&device, &mut host)?;
            }
            stream.synchronize()?;
            out.push(cell(kind, "d2h", bytes, copies, t.elapsed().as_secs_f64()));
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_cell_converts_seconds_to_microseconds_and_gigabytes_per_second() {
        let c = cell(HostKind::Pinned, "h2d", 1_000_000, 1000, 1.0);
        assert_eq!(c.us_per_copy, 1000.0);
        assert_eq!(c.gb_per_s, 1.0);
        assert_eq!(c.direction, "h2d");
    }
}
