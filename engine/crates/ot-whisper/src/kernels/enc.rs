//! Launchers of the `wenc` and `wgelu` areas: the encoder glue around the GEMMs and the exact
//! GELU (WN plan section 2.4, rows 1-7 and 9). Host references: [`crate::reference::enc`].

use cudakit::Error;
use cudakit::cudarc::driver::{CudaFunction, CudaStream, CudaViewMut, PushKernelArg};

use super::launch::{elements, words};
use super::{WhisperKernels, WhisperRuntime};

/// The `wenc` entry points the host looks up.
pub const ENC_ENTRIES: &[&str] = &[];

/// The `wgelu` entry points the host looks up.
pub const GELU_ENTRIES: &[&str] = &[GELU_ERF];

/// Exact-erf GELU in place over FP16 pairs.
const GELU_ERF: &str = "wgelu_erf";

/// The exact GELU, `nn.GELU()`, in place over FP16 activations.
///
/// The kernel calls libdevice's `erff` in PyTorch's FP32 expression and rounds once, so it is
/// PyTorch's GELU bit for bit; why it is its own area is in the kernel's docs
/// (`engine/kernels/ot-whisper-kernels/src/wgelu.rs`).
#[derive(Debug)]
pub struct Gelu {
    function: CudaFunction,
}

impl Gelu {
    /// Loads the `wgelu` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load(runtime: &WhisperRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(WhisperKernels::Gelu)?;
        Ok(Self {
            function: kernels.function(GELU_ERF)?,
        })
    }

    /// Queues GELU over `x` (FP16 bits, an even number of values) on `stream`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for an odd length; the driver's error when the launch fails.
    pub fn launch(&self, stream: &CudaStream, x: &mut CudaViewMut<'_, u16>) -> Result<(), Error> {
        let count = words("gelu input", x.len())?;
        let grid = elements("gelu words", x.len() / 2)?;
        let mut launch = stream.launch_builder(&self.function);
        launch.arg(x).arg(&count);
        // SAFETY: `wgelu_erf(x: DisjointSlice<u32>)` in cuda-oxide's ABI is a device pointer and a
        // u64 length in u32 words: `x` holds `2 · count` FP16 values, 4-byte aligned like every
        // view of an FP16 buffer at an even offset, and each thread touches only word `index`.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}
