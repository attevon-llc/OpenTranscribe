//! Linear layers whose weight is packed once, at load, for the products a decoder step makes.
//!
//! A decoder step multiplies a few rows by a large weight, so its cost is reading that weight.
//! [`crate::gemm`]'s sgemm (`matrixmultiply` 0.3.11) packs the weight into the micro-kernel's
//! panel layout on every call and has no way to keep a packed copy; `rten-gemm` 0.28.0 does
//! ([`GemmExecutor::prepack_b`]), so a [`PackedWeight`] is packed once and every step reads the
//! panels directly: 2.4 to 5.7 times faster on Whisper's decode shapes (1 to 40 rows), and no
//! faster on an encoder's 1500 rows, where the packing is a small share of the product.
//!
//! **The same bits as [`Compute::linear`].** rten-gemm's FMA kernel (`x86_64-f32-fma`) sums each
//! output over the depth in blocks fixed by the depth alone (`kc = min(256, k)` for `f32`), in
//! order, as `matrixmultiply`'s does, and a packed weight never takes the vector-matrix path
//! (`gemv`, another summation order, used only when both inputs are unpacked and there is one
//! row). Measured on this repository's x86-64 FMA hosts: every element of every decode shape
//! equals `matrixmultiply`'s bit for bit, whatever rows share the product and however many
//! threads split it (`tests/packed.rs`). The AVX-512 (`x86_64-f32-avx512`) and NEON
//! (`aarch64-f32-neon`) kernels have not been compared on a host that has them; the `#[ignore]`d
//! test in `tests/packed.rs` is the check to run there.
//!
//! The product runs on the [`Compute`] pool: rten-gemm splits it by column blocks and row blocks
//! over `rayon`'s current pool, which inside [`rayon::ThreadPool::install`] is this one.
//!
//! Docs: <https://docs.rs/rten-gemm/0.28.0/rten_gemm/struct.GemmExecutor.html#method.prepack_b>,
//! <https://docs.rs/rten-gemm/0.28.0/rten_gemm/struct.GemmExecutor.html#method.gemm>,
//! <https://docs.rs/rten-gemm/0.28.0/rten_gemm/enum.GemmInputB.html>.

use rten_gemm::{GemmExecutor, GemmInputA, GemmInputB, GemmOptions, PackedBMatrix};
use rten_tensor::NdTensorView;

use crate::{Compute, CpuError};

/// A linear layer's weight (`[outputs][inputs]`), packed for this host's GEMM kernel.
#[derive(Clone)]
pub struct PackedWeight {
    packed: PackedBMatrix<f32>,
    inputs: usize,
    outputs: usize,
}

impl std::fmt::Debug for PackedWeight {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("PackedWeight")
            .field("inputs", &self.inputs)
            .field("outputs", &self.outputs)
            .finish_non_exhaustive()
    }
}

impl PackedWeight {
    /// Inputs per row.
    #[must_use]
    pub fn inputs(&self) -> usize {
        self.inputs
    }

    /// Outputs per row.
    #[must_use]
    pub fn outputs(&self) -> usize {
        self.outputs
    }
}

thread_local! {
    /// The GEMM the packed products use: the fastest kernel this CPU supports, the same on every
    /// thread (`GemmExecutor::default` picks it by the CPU's features), so a weight packed on one
    /// thread multiplies on any other. One per thread because the executor is `Sync` but not
    /// `Send` (its kernel is a `Box<dyn Kernel + Sync>`).
    static GEMM: GemmExecutor<f32> = GemmExecutor::default();
}

impl Compute {
    /// Packs `w` (`[outputs][inputs]`, row-major) for [`Self::linear_packed`].
    ///
    /// # Errors
    ///
    /// [`CpuError::Shape`] when `w` is not a whole number of rows of `inputs`.
    pub fn pack(&self, w: &[f32], inputs: usize) -> Result<PackedWeight, CpuError> {
        if inputs == 0 || w.is_empty() || !w.len().is_multiple_of(inputs) {
            return Err(CpuError::Shape(format!(
                "a weight of {} values over {inputs} inputs",
                w.len()
            )));
        }
        let outputs = w.len() / inputs;
        // The product's B is wᵀ, `[inputs][outputs]`: w read with strides (1, inputs).
        let b = NdTensorView::from_data_with_strides([inputs, outputs], w, [1, inputs])
            .map_err(|e| CpuError::Shape(format!("weight {outputs}x{inputs}: {e}")))?;
        Ok(PackedWeight {
            packed: GEMM.with(|gemm| gemm.prepack_b(b)),
            inputs,
            outputs,
        })
    }

    /// `x · wᵀ + bias` for `x: [rows][w.inputs()]` on a weight packed by [`Self::pack`], on the
    /// pool: the same bits as [`Self::linear`] on the unpacked weight (module docs).
    ///
    /// # Errors
    ///
    /// [`CpuError::Shape`] when `x` is not whole rows or the bias is not one value per output;
    /// [`CpuError::Gemm`] when the weight was packed for another kernel.
    pub fn linear_packed(
        &self,
        x: &[f32],
        w: &PackedWeight,
        bias: Option<&[f32]>,
    ) -> Result<Vec<f32>, CpuError> {
        let (inputs, outputs) = (w.inputs, w.outputs);
        if !x.len().is_multiple_of(inputs) || bias.is_some_and(|b| b.len() != outputs) {
            return Err(CpuError::Shape(format!(
                "linear over {inputs} inputs and {outputs} outputs: x holds {}, the bias {}",
                x.len(),
                bias.map_or(0, <[f32]>::len)
            )));
        }
        let rows = x.len() / inputs;
        if rows == 0 {
            return Ok(Vec::new());
        }
        // A bias is the initial value of `y`, accumulated into (`beta = 1`), as `linear` does.
        let (mut y, beta) = match bias {
            Some(b) => (b.repeat(rows), 1.0),
            None => (vec![0.0f32; rows * outputs], 0.0),
        };
        let a = NdTensorView::from_data([rows, inputs], x);
        let opts = GemmOptions {
            beta,
            ..GemmOptions::default()
        };
        self.pool
            .install(|| {
                GEMM.with(|gemm| {
                    gemm.gemm(
                        &mut y,
                        GemmInputA::Unpacked(a),
                        GemmInputB::Packed(&w.packed),
                        opts,
                    )
                })
            })
            .map_err(|e| CpuError::Gemm(e.to_string()))?;
        Ok(y)
    }

    /// The name of the GEMM kernel [`Self::pack`] and [`Self::linear_packed`] use on this CPU
    /// (`x86_64-f32-fma`, `x86_64-f32-avx512`, `aarch64-f32-neon`, ...).
    #[must_use]
    pub fn gemm_kernel(&self) -> String {
        GEMM.with(|gemm| gemm.kernel_name().to_owned())
    }
}
