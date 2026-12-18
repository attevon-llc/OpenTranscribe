//! The skinny GEMM launches of [`DecoderStep`]: `wdec_gemv_{1,2,4,8}`. Host reference:
//! [`crate::reference::dec::gemv`].

use cudakit::cudarc::driver::{CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg};
use cudakit::{Error, check_len, element_count};

use super::DecoderStep;
use crate::kernels::launch::{u32_of, words};

/// The entry points, by the largest row count each serves.
pub(super) const ENTRIES: [&str; 4] = ["wdec_gemv_1", "wdec_gemv_2", "wdec_gemv_4", "wdec_gemv_8"];

/// Most rows a GEMV takes; more go to a cuBLASLt plan.
pub const MAX_ROWS: usize = 8;

/// Threads per block: eight warps of four output columns each.
const THREADS: u32 = 256;

/// Output columns per block.
const BLOCK_COLUMNS: usize = 32;

/// One linear layer's FP16 weights: `w` `[outputs][inputs]` and an optional bias `[outputs]`.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Linear<'a> {
    /// The weight, row-major.
    pub w: &'a CudaView<'a, u16>,
    /// The bias, if the layer has one.
    pub bias: Option<&'a CudaView<'a, u16>>,
    /// Output features `n`.
    pub outputs: usize,
    /// Input features `k`, a multiple of 8.
    pub inputs: usize,
}

/// The variant for `rows` rows: the smallest of 1, 2, 4, 8 that holds them.
fn variant(rows: usize) -> Option<usize> {
    [1, 2, 4, 8].iter().position(|mr| rows <= *mr)
}

impl DecoderStep {
    /// `y = round(x · wᵀ + bias)` for `x` `[rows][inputs]` FP16 with `rows <= MAX_ROWS`, into
    /// `y` `[rows][outputs]` FP16.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `linear` or an input width that
    /// is not a multiple of 8, [`Error::DimensionOverflow`] for more than [`MAX_ROWS`] rows; a
    /// launch error.
    pub(crate) fn gemv(
        &self,
        stream: &CudaStream,
        x: &CudaView<'_, u16>,
        linear: &Linear<'_>,
        y: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), Error> {
        let Linear {
            w,
            bias,
            outputs,
            inputs,
        } = *linear;
        if inputs == 0 || !inputs.is_multiple_of(8) {
            return Err(Error::BufferLength {
                context: "wdec_gemv inputs, a multiple of 8",
                expected: inputs.div_ceil(8).max(1) * 8,
                actual: inputs,
            });
        }
        let rows = x.len() / inputs;
        check_len("wdec_gemv x, whole rows", rows * inputs, x.len())?;
        check_len(
            "wdec_gemv w",
            element_count("wdec_gemv", &[outputs, inputs])?,
            w.len(),
        )?;
        if let Some(b) = bias {
            check_len("wdec_gemv bias", outputs, b.len())?;
        }
        check_len(
            "wdec_gemv y",
            element_count("wdec_gemv", &[rows, outputs])?,
            y.len(),
        )?;
        if rows == 0 || outputs == 0 {
            return Ok(());
        }
        let function =
            variant(rows)
                .and_then(|v| self.gemv.get(v))
                .ok_or(Error::DimensionOverflow {
                    context: "wdec_gemv rows (at most 8)",
                    value: rows,
                })?;
        let lens = [
            words("wdec_gemv x", x.len())?,
            words("wdec_gemv w", w.len())?,
            bias.map_or(0, |b| b.len() as u64),
            y.len() as u64,
        ];
        let dims = [
            u32_of("rows", rows)?,
            u32_of("outputs", outputs)?,
            u32_of("inputs", inputs)?,
        ];
        let null = 0u64;
        let grid = LaunchConfig {
            grid_dim: (
                u32_of("gemv blocks", outputs.div_ceil(BLOCK_COLUMNS))?,
                1,
                1,
            ),
            block_dim: (THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = stream.launch_builder(function);
        launch.arg(x).arg(&lens[0]).arg(w).arg(&lens[1]);
        match bias {
            Some(b) => launch.arg(b),
            None => launch.arg(&null),
        };
        launch.arg(&lens[2]).arg(y).arg(&lens[3]);
        for dim in &dims {
            launch.arg(dim);
        }
        // SAFETY: `wdec_gemv_<mr>(x: &[u32], w: &[u32], bias: &[u16], y: DisjointSlice<u16>, m,
        // n, k: u32)`, each slice as pointer and u64 length (`x`, `w` in words); `rows <= mr` of
        // the chosen variant, `k` a multiple of 8, every length checked against the shape; a
        // missing bias is an empty slice, which the kernel reads as none; `ceil(n / 32)` blocks
        // of 256 threads cover every output column.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::variant;

    #[test]
    fn each_row_count_takes_the_smallest_variant_that_holds_it() {
        let picked: Vec<Option<usize>> = (0..=9).map(variant).collect();
        assert_eq!(
            picked,
            [
                Some(0),
                Some(0),
                Some(1),
                Some(2),
                Some(2),
                Some(3),
                Some(3),
                Some(3),
                Some(3),
                None
            ]
        );
    }
}
