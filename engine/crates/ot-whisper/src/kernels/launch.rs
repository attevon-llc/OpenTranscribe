//! Launch shapes and argument helpers shared by the area launchers.

use cudakit::Error;
use cudakit::cudarc::driver::LaunchConfig;

/// Threads per block of the one-thread-per-element kernels.
pub(crate) const ELEMENT_THREADS: u32 = 256;

/// `value` as a 32-bit launch argument or grid dimension.
///
/// # Errors
///
/// [`Error::DimensionOverflow`] when it does not fit.
pub fn u32_of(context: &'static str, value: usize) -> Result<u32, Error> {
    u32::try_from(value).map_err(|_| Error::DimensionOverflow { context, value })
}

/// A 1-D grid of `ELEMENT_THREADS`-thread blocks covering `count` threads.
///
/// # Errors
///
/// [`Error::DimensionOverflow`] when the grid does not fit.
pub fn elements(context: &'static str, count: usize) -> Result<LaunchConfig, Error> {
    let count = u32_of(context, count)?;
    Ok(LaunchConfig {
        grid_dim: (count.div_ceil(ELEMENT_THREADS).max(1), 1, 1),
        block_dim: (ELEMENT_THREADS, 1, 1),
        shared_mem_bytes: 0,
    })
}

/// `len` FP16 values as the number of packed `u32` words a pairwise kernel walks.
///
/// # Errors
///
/// [`Error::BufferLength`] when `len` is odd.
pub fn words(context: &'static str, len: usize) -> Result<u64, Error> {
    if !len.is_multiple_of(2) {
        return Err(Error::BufferLength {
            context,
            expected: len + 1,
            actual: len,
        });
    }
    Ok((len / 2) as u64)
}

/// Bytes of the 16-byte loads (`cuda_device::vector::U32x4`) a kernel reads a buffer with.
pub(crate) const QUAD_BYTES: usize = 16;

/// Checks a buffer a kernel reads as 16-byte quads: its device `address` is 16-byte aligned and
/// its `bytes` are a whole number of quads. Device allocations are 256-byte aligned, so this
/// refuses only a view taken at an offset that is not.
///
/// # Errors
///
/// [`Error::Unsupported`] naming `context` when either does not hold.
pub(crate) fn check_quads(context: &'static str, address: u64, bytes: usize) -> Result<(), Error> {
    if !address.is_multiple_of(QUAD_BYTES as u64) {
        return Err(Error::Unsupported {
            context,
            reason: format!("device address {address:#x} is not {QUAD_BYTES}-byte aligned"),
        });
    }
    if !bytes.is_multiple_of(QUAD_BYTES) {
        return Err(Error::Unsupported {
            context,
            reason: format!("{bytes} bytes are not a whole number of {QUAD_BYTES}-byte quads"),
        });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{QUAD_BYTES, check_quads, elements, words};

    #[test]
    fn element_grids_cover_every_thread_and_words_need_pairs() {
        let grid = elements("t", 513).unwrap();
        assert!(grid.grid_dim.0 * grid.block_dim.0 >= 513);
        assert_eq!(grid.grid_dim.0, 3);
        assert_eq!(elements("t", 0).unwrap().grid_dim.0, 1);
        assert_eq!(words("t", 8).unwrap(), 4);
        assert!(words("t", 7).is_err());
    }

    #[test]
    fn quads_need_an_aligned_address_and_whole_quads() {
        let base = 0x7f00_0000_0100_u64;
        check_quads("t", base, 4096).unwrap();
        check_quads("t", base + QUAD_BYTES as u64, 0).unwrap();
        for offset in [2, 4, 8, 12] {
            assert!(
                check_quads("t", base + offset, 4096).is_err(),
                "address +{offset}"
            );
        }
        for bytes in [2, 4, 8, 4100] {
            assert!(check_quads("t", base, bytes).is_err(), "{bytes} bytes");
        }
    }
}
