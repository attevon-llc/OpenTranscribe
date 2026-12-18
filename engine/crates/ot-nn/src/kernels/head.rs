//! Launchers of the `nhead` area: sigmoid and softmax of FP32 classifier logits.
//! Host references: [`crate::reference::head`].

use cudakit::Error;
use cudakit::cudarc::driver::{CudaFunction, CudaStream, CudaViewMut, LaunchConfig, PushKernelArg};
use ot_whisper::kernels::launch::{elements, u32_of};

use super::{NnKernels, NnRuntime};

/// The `nhead` entry points the host looks up.
pub(crate) const ENTRIES: &[&str] = &[SIGMOID, SOFTMAX];

const SIGMOID: &str = "nhead_sigmoid";
const SOFTMAX: &str = "nhead_softmax";

/// Most logits per row the softmax takes; the kernel's `MAX_LOGITS`.
pub const MAX_LOGITS: usize = 64;

/// The `nhead` kernels.
#[derive(Debug)]
pub struct HeadKernels {
    sigmoid: CudaFunction,
    softmax: CudaFunction,
}

impl HeadKernels {
    /// Loads the `nhead` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(NnKernels::Head)?;
        Ok(Self {
            sigmoid: kernels.function(SIGMOID)?,
            softmax: kernels.function(SOFTMAX)?,
        })
    }

    /// Sigmoid in place over FP32 `x`.
    ///
    /// # Errors
    ///
    /// The driver's error when the launch fails.
    pub fn sigmoid(&self, stream: &CudaStream, x: &mut CudaViewMut<'_, f32>) -> Result<(), Error> {
        if x.is_empty() {
            return Ok(());
        }
        let (len, grid) = (x.len() as u64, elements("nhead_sigmoid", x.len())?);
        let mut launch = stream.launch_builder(&self.sigmoid);
        launch.arg(x).arg(&len);
        // SAFETY: `nhead_sigmoid(x: DisjointSlice<f32>)`, pointer and u64 length; each thread
        // touches only its own element.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// Softmax in place over each row of `n` (1 to [`MAX_LOGITS`]) FP32 values of `x`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for `n` out of range or `x` not whole rows; a launch error.
    pub fn softmax(
        &self,
        stream: &CudaStream,
        x: &mut CudaViewMut<'_, f32>,
        n: usize,
    ) -> Result<(), Error> {
        if !(1..=MAX_LOGITS).contains(&n) || !x.len().is_multiple_of(n) {
            return Err(Error::BufferLength {
                context: "nhead_softmax rows of 1 to 64 logits",
                expected: n.clamp(1, MAX_LOGITS),
                actual: x.len(),
            });
        }
        let rows = x.len() / n;
        if rows == 0 {
            return Ok(());
        }
        let (len, n32) = (x.len() as u64, u32_of("n", n)?);
        let grid = LaunchConfig {
            grid_dim: (u32_of("rows", rows)?, 1, 1),
            block_dim: (32, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = stream.launch_builder(&self.softmax);
        launch.arg(x).arg(&len).arg(&n32);
        // SAFETY: `nhead_softmax(x: DisjointSlice<f32>, n: u32)`, pointer and u64 length; `x`
        // is whole rows of `n <= 64`, one warp per row, lane `l` touching elements `l` and
        // `l + 32` of its row only.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}
