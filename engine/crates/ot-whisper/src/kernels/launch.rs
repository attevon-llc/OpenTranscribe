//! Launch shapes and argument helpers shared by the area launchers.

use cudakit::Error;
use cudakit::cudarc::driver::LaunchConfig;

/// Threads per block of the one-thread-per-element kernels.
pub const ELEMENT_THREADS: u32 = 256;

/// `value` as a 32-bit launch argument or grid dimension.
///
/// # Errors
///
/// [`Error::DimensionOverflow`] when it does not fit.
pub fn u32_of(context: &'static str, value: usize) -> Result<u32, Error> {
    u32::try_from(value).map_err(|_| Error::DimensionOverflow { context, value })
}

/// A 1-D grid of [`ELEMENT_THREADS`]-thread blocks covering `count` threads.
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

#[cfg(test)]
mod tests {
    use super::{elements, words};

    #[test]
    fn element_grids_cover_every_thread_and_words_need_pairs() {
        let grid = elements("t", 513).unwrap();
        assert!(grid.grid_dim.0 * grid.block_dim.0 >= 513);
        assert_eq!(grid.grid_dim.0, 3);
        assert_eq!(elements("t", 0).unwrap().grid_dim.0, 1);
        assert_eq!(words("t", 8).unwrap(), 4);
        assert!(words("t", 7).is_err());
    }
}
