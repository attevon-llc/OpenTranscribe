//! Launchers of the `wenc` area's INT8 passes, `wenc_q8_rows` and `wenc_q8_dequant`: the
//! activation quantize before, and the dequantize with bias after, the encoder's INT8 products.
//! Host mirror: [`crate::quant`].

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len};

use super::enc::ROW_THREADS;
use super::launch::{elements, u32_of, words};
use super::{WhisperArea, WhisperKernels};

/// The activation quantize pass (listed in [`super::enc::ENC_ENTRIES`]).
pub(crate) const ROWS: &str = "wenc_q8_rows";
/// The dequantize-with-bias pass (listed in [`super::enc::ENC_ENTRIES`]).
pub(crate) const DEQUANT: &str = "wenc_q8_dequant";

/// An INT8 product's output side: the per-row activation scales, the weight's per-output scales
/// and the FP16 bias.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Dequant<'a> {
    /// `[rows]`, from [`Q8Glue::quantize_rows`].
    pub sx: &'a CudaView<'a, f32>,
    /// `[outputs]`, the weight's `.qscale`.
    pub sw: &'a CudaView<'a, f32>,
    /// `[outputs]` FP16.
    pub b: &'a CudaView<'a, u16>,
}

/// The two INT8 passes, loaded from the `wenc` area.
#[derive(Debug)]
pub(crate) struct Q8Glue {
    rows: CudaFunction,
    dequant: CudaFunction,
}

/// `len` values in whole elements of four (`len` a multiple of 4), as `u32` words of INT8.
fn quads(context: &'static str, len: usize) -> Result<u64, Error> {
    if !len.is_multiple_of(4) {
        return Err(Error::BufferLength {
            context,
            expected: len.next_multiple_of(4),
            actual: len,
        });
    }
    Ok((len / 4) as u64)
}

impl Q8Glue {
    /// Loads the INT8 passes of the `wenc` area through any runtime that carries it.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in, not built for this device, or lacks
    /// the entries.
    pub(crate) fn load<K: WhisperArea>(runtime: &cudakit::Runtime<K>) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(K::whisper(WhisperKernels::Enc))?;
        Ok(Self {
            rows: kernels.function(ROWS)?,
            dequant: kernels.function(DEQUANT)?,
        })
    }

    /// Quantizes `x` `[rows, cols]` FP16 into `q` `[rows, cols]` INT8 and `scale` `[rows]`
    /// (`cols` a multiple of 4).
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for buffers that are not `rows` whole rows; a launch error.
    pub(crate) fn quantize_rows(
        &self,
        stream: &CudaStream,
        x: &CudaView<'_, u16>,
        q: &mut CudaViewMut<'_, i8>,
        scale: &mut CudaViewMut<'_, f32>,
    ) -> Result<(), Error> {
        let rows = scale.len();
        if rows == 0 || !x.len().is_multiple_of(rows) {
            return Err(Error::BufferLength {
                context: "q8 rows: activations of whole rows",
                expected: rows.max(1) * x.len().div_ceil(rows.max(1)),
                actual: x.len(),
            });
        }
        let cols = x.len() / rows;
        check_len("q8 rows: INT8 output", x.len(), q.len())?;
        let (x_words, q_words) = (
            words("q8 rows x", x.len())?,
            quads("q8 rows cols", x.len())?,
        );
        quads("q8 rows cols", cols)?;
        let cols32 = u32_of("cols", cols)?;
        let rows64 = rows as u64;
        let grid = LaunchConfig {
            grid_dim: (u32_of("rows", rows)?, 1, 1),
            block_dim: (ROW_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = stream.launch_builder(&self.rows);
        launch
            .arg(x)
            .arg(&x_words)
            .arg(q)
            .arg(&q_words)
            .arg(scale)
            .arg(&rows64)
            .arg(&cols32);
        // SAFETY: `wenc_q8_rows(x: &[u32], q: DisjointSlice<u32>, scale: DisjointSlice<f32>,
        // cols: u32)`; `x` and `q` hold `rows` whole rows of `cols` (a multiple of 4) values,
        // `scale` `rows`; one block of ROW_THREADS (a multiple of 32) per row.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// `y = f16(acc · sx[row] · sw[col] + b[col])` over `acc` `[rows, outputs]` INT32.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for mismatched buffers or an odd width; a launch error.
    pub(crate) fn dequantize(
        &self,
        stream: &CudaStream,
        acc: &CudaView<'_, i32>,
        out: Dequant<'_>,
        y: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), Error> {
        let (rows, n) = (out.sx.len(), out.sw.len());
        check_len("q8 dequant: INT32 sums", rows * n, acc.len())?;
        check_len("q8 dequant: output", rows * n, y.len())?;
        check_len("q8 dequant: bias", n, out.b.len())?;
        let (b_words, y_words) = (words("q8 dequant n", n)?, words("q8 dequant y", y.len())?);
        let (rows32, n32) = (u32_of("rows", rows)?, u32_of("n", n)?);
        let (acc_len, rows64, n64) = (acc.len() as u64, rows as u64, n as u64);
        let grid = elements("q8 dequant", rows * n / 2)?;
        let mut launch = stream.launch_builder(&self.dequant);
        launch
            .arg(acc)
            .arg(&acc_len)
            .arg(out.sx)
            .arg(&rows64)
            .arg(out.sw)
            .arg(&n64)
            .arg(out.b)
            .arg(&b_words)
            .arg(y)
            .arg(&y_words)
            .arg(&rows32)
            .arg(&n32);
        // SAFETY: `wenc_q8_dequant(acc: &[i32], sx: &[f32], sw: &[f32], b: &[u32],
        // y: DisjointSlice<u32>, rows: u32, n: u32)`; `acc` and `y` hold `rows · n` values with
        // `n` even, `sx` `rows`, `sw` and `b` `n`; one thread per word of `y`.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}
