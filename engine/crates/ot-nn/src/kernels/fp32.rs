//! Launchers of the `nf32` area: the FP32 mode's residual add + layer norm and exact GELU,
//! the FP32 counterparts of `wenc_add_layernorm` and `wgelu_erf`. Host references:
//! `ot_whisper::reference::ops` (`add_inplace`, `layer_norm_eps`, `gelu_erf`).

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len};
use ot_whisper::kernels::launch::{elements, u32_of};

use super::{NnKernels, NnRuntime};

/// The `nf32` entry points the host looks up.
pub(crate) const ENTRIES: &[&str] = &[ADD_LAYERNORM, GELU_ERF];

const ADD_LAYERNORM: &str = "nf32_add_layernorm";
const GELU_ERF: &str = "nf32_gelu_erf";

/// Threads per block of the layer norm, one block per row (as `wenc_add_layernorm`).
pub(crate) const ROW_THREADS: u32 = 128;

/// A layer norm's FP32 weight and bias, `[d]` each, and its epsilon.
#[derive(Debug, Clone, Copy)]
pub struct Norm32<'a> {
    /// The weight.
    pub w: &'a CudaView<'a, f32>,
    /// The bias.
    pub b: &'a CudaView<'a, f32>,
    /// The epsilon added to the variance (the model config's `layer_norm_eps`).
    pub eps: f32,
}

/// The `nf32` kernels.
#[derive(Debug)]
pub struct Fp32Glue {
    add_layernorm: CudaFunction,
    gelu: CudaFunction,
}

impl Fp32Glue {
    /// Loads the `nf32` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(NnKernels::F32)?;
        Ok(Self {
            add_layernorm: kernels.function(ADD_LAYERNORM)?,
            gelu: kernels.function(GELU_ERF)?,
        })
    }

    /// `x = x + dx`, then `dx = layernorm(x) · w + b`, over FP32 rows of `d = w.len()`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for an `x` that is not whole rows, a `dx` of another length or a
    /// bias of another width; a launch error.
    pub fn add_layernorm(
        &self,
        stream: &CudaStream,
        x: &mut CudaViewMut<'_, f32>,
        dx: &mut CudaViewMut<'_, f32>,
        norm: Norm32<'_>,
    ) -> Result<(), Error> {
        let d = norm.w.len();
        if d == 0 || !x.len().is_multiple_of(d) {
            return Err(Error::BufferLength {
                context: "nf32_add_layernorm input, whole rows of d",
                expected: d.max(1) * x.len().div_ceil(d.max(1)),
                actual: x.len(),
            });
        }
        check_len("nf32_add_layernorm bias", d, norm.b.len())?;
        check_len("nf32_add_layernorm delta", x.len(), dx.len())?;
        let rows = x.len() / d;
        if rows == 0 {
            return Ok(());
        }
        let (n, dn) = (x.len() as u64, d as u64);
        let d32 = u32_of("d", d)?;
        let grid = LaunchConfig {
            grid_dim: (u32_of("rows", rows)?, 1, 1),
            block_dim: (ROW_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let mut launch = stream.launch_builder(&self.add_layernorm);
        launch
            .arg(x)
            .arg(&n)
            .arg(dx)
            .arg(&n)
            .arg(norm.w)
            .arg(&dn)
            .arg(norm.b)
            .arg(&dn)
            .arg(&d32)
            .arg(&norm.eps);
        // SAFETY: `nf32_add_layernorm(x: DisjointSlice<f32>, dx: DisjointSlice<f32>, w: &[f32],
        // b: &[f32], d: u32, eps: f32)`, each slice as pointer and u64 length; `x` and `dx` are
        // distinct views (two `&mut` borrows) of `rows` whole rows of `d`, `w` and `b` hold `d`;
        // one block of ROW_THREADS (a multiple of 32) per row.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }

    /// Exact-erf GELU in place over FP32 values.
    ///
    /// # Errors
    ///
    /// The driver's error when the launch fails; a length past `u32`.
    pub fn gelu(&self, stream: &CudaStream, x: &mut CudaViewMut<'_, f32>) -> Result<(), Error> {
        if x.is_empty() {
            return Ok(());
        }
        let n = x.len() as u64;
        let grid = elements("nf32_gelu_erf values", x.len())?;
        let mut launch = stream.launch_builder(&self.gelu);
        launch.arg(x).arg(&n);
        // SAFETY: `nf32_gelu_erf(x: DisjointSlice<f32>)` is a device pointer and a u64 length;
        // each thread touches only its own value, and threads past the length do nothing.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}
