//! Launchers of the `npool` area: masked mean pooling, the pooler's tanh and L2
//! normalisation. Host references: [`crate::reference::pool`].

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};
use ot_whisper::kernels::launch::{elements, u32_of, words};

use super::{NnKernels, NnRuntime};

/// The `npool` entry points the host looks up.
pub(crate) const ENTRIES: &[&str] = &[MEAN, CLS_TANH, L2NORM];

const MEAN: &str = "npool_mean";
const CLS_TANH: &str = "npool_cls_tanh";
const L2NORM: &str = "npool_l2norm";

/// Threads per block of the mean (one per FP16 pair of a row) and the L2 norm (per row).
pub(crate) const POOL_THREADS: u32 = 128;

/// The `npool` kernels.
#[derive(Debug)]
pub struct PoolKernels {
    mean: CudaFunction,
    cls_tanh: CudaFunction,
    l2norm: CudaFunction,
}

impl PoolKernels {
    /// Loads the `npool` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(NnKernels::Pool)?;
        Ok(Self {
            mean: kernels.function(MEAN)?,
            cls_tanh: kernels.function(CLS_TANH)?,
            l2norm: kernels.function(L2NORM)?,
        })
    }

    /// The masked mean of each item of `x` (`[batch · seq, d]` FP16, `batch = lens.len()`) over
    /// its first `lens[g]` rows, into `out` (`[batch, d]` FP32).
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for an odd `d` or mismatched buffers; a launch error.
    pub fn mean(
        &self,
        stream: &CudaStream,
        (x, lens): (&CudaView<'_, u16>, &CudaView<'_, u32>),
        out: &mut CudaViewMut<'_, f32>,
        (seq, d): (usize, usize),
    ) -> Result<(), Error> {
        let batch = lens.len();
        let half_d = words("npool_mean d", d)?;
        check_len(
            "npool_mean input",
            element_count("npool_mean", &[batch, seq, d])?,
            x.len(),
        )?;
        check_len(
            "npool_mean output",
            element_count("npool_mean", &[batch, d])?,
            out.len(),
        )?;
        if out.is_empty() {
            return Ok(());
        }
        let lens_len = [
            words("npool_mean", x.len())?,
            batch as u64,
            out.len() as u64,
        ];
        let (d32, seq32) = (u32_of("d", d)?, u32_of("seq", seq)?);
        let grid = LaunchConfig {
            grid_dim: (
                u32_of(
                    "column blocks",
                    (half_d as usize).div_ceil(POOL_THREADS as usize),
                )?,
                u32_of("items", batch)?,
                1,
            ),
            block_dim: (POOL_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = stream.launch_builder(&self.mean);
        launch
            .arg(x)
            .arg(&lens_len[0])
            .arg(lens)
            .arg(&lens_len[1])
            .arg(out)
            .arg(&lens_len[2])
            .arg(&d32)
            .arg(&seq32);
        // SAFETY: `npool_mean(x: &[u32], lens: &[u32], out: DisjointSlice<f32>, d: u32,
        // seq: u32)`, slices as pointer and u64 length, `x` in words (`d` even); `x` is `batch`
        // items of `seq` rows of `d`, the kernel clamps each length to `seq`, `out` holds
        // `batch · d`; grid (column blocks, items), one thread per word of a row.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// `tanh` in place over FP16 `x` (an even number of values): the pooler's activation.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for an odd length; a launch error.
    pub fn cls_tanh(&self, stream: &CudaStream, x: &mut CudaViewMut<'_, u16>) -> Result<(), Error> {
        let count = words("npool_cls_tanh", x.len())?;
        if count == 0 {
            return Ok(());
        }
        let grid = elements("npool_cls_tanh", x.len() / 2)?;
        let mut launch = stream.launch_builder(&self.cls_tanh);
        launch.arg(x).arg(&count);
        // SAFETY: `npool_cls_tanh(x: DisjointSlice<u32>)`, a device pointer and a u64 length in
        // words; `x` holds `2 · count` FP16 values, 4-byte aligned, and each thread touches only
        // its own word.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// L2 normalisation in place of each FP32 row of `d` of `x`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] when `x` is not whole rows; a launch error.
    pub fn l2norm(
        &self,
        stream: &CudaStream,
        x: &mut CudaViewMut<'_, f32>,
        d: usize,
    ) -> Result<(), Error> {
        if d == 0 || !x.len().is_multiple_of(d) {
            return Err(Error::BufferLength {
                context: "npool_l2norm rows",
                expected: d.max(1) * x.len().div_ceil(d.max(1)),
                actual: x.len(),
            });
        }
        let rows = x.len() / d;
        if rows == 0 {
            return Ok(());
        }
        let (len, d32) = (x.len() as u64, u32_of("d", d)?);
        let grid = LaunchConfig {
            grid_dim: (u32_of("rows", rows)?, 1, 1),
            block_dim: (POOL_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = stream.launch_builder(&self.l2norm);
        launch.arg(x).arg(&len).arg(&d32);
        // SAFETY: `npool_l2norm(x: DisjointSlice<f32>, d: u32)`, pointer and u64 length; `x` is
        // whole rows of `d`, one block of POOL_THREADS (a multiple of 32) per row.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}
