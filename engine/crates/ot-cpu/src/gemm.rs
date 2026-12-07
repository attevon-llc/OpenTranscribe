//! Single-threaded single-precision matrix products over strided row-major views.
//!
//! Both products run `matrixmultiply`'s `sgemm` through ndarray's `general_mat_mul`: BLIS-style
//! packing and an FMA/AVX2 (x86-64) or NEON (aarch64) micro-kernel chosen at run time. The
//! operands are views with a leading dimension, so a head's slice of a fused `[seq][3d]`
//! projection multiplies without a copy. A view is bounds-checked when it is built
//! ([`ndarray::ArrayView2::from_shape`]), so no `unsafe` is needed here.
//!
//! **Each output element is the same sum whatever else is in the call.** The micro-kernel
//! accumulates over `k` in blocks fixed by `k` alone (`kc`, `matrixmultiply`'s
//! `archparam_defaults.rs`), and an edge tile runs the same kernel on a zero-padded panel
//! (`gemm.rs` `masked_kernel`), so an element does not depend on how many rows or columns share
//! the product or on how a caller splits them across threads (`tests/compute.rs` pins it). The
//! products here keep `alpha = 1`, where a full tile's `fma(1, ab, c)` and an edge tile's
//! `c + ab` round the same. `gemm` 0.19.0 does not have this property: a product of at most 256
//! outputs with depth-contiguous operands takes its horizontal dot-product kernels
//! (`gemm-common` 0.19.0 `src/gemm.rs:260`), another summation order
//! (`docs/design/v080_cpu_whisper_plan.md` section 2.2).
//!
//! Docs: <https://docs.rs/ndarray/0.17.2/ndarray/linalg/fn.general_mat_mul.html>,
//! <https://docs.rs/matrixmultiply/0.3.11/matrixmultiply/fn.sgemm.html>.

use ndarray::linalg::general_mat_mul;
use ndarray::{ArrayView2, ArrayViewMut2, ShapeBuilder};

use crate::CpuError;

/// A read-only row-major matrix: element `(r, c)` is `data[r * ld + c]`.
#[derive(Debug, Clone, Copy)]
pub struct Mat<'a> {
    data: &'a [f32],
    rows: usize,
    cols: usize,
    ld: usize,
}

impl<'a> Mat<'a> {
    /// `rows × cols` over `data` with leading dimension `ld` (`ld >= cols`; `cols` for a dense
    /// matrix).
    #[must_use]
    pub fn new(data: &'a [f32], rows: usize, cols: usize, ld: usize) -> Self {
        Self {
            data,
            rows,
            cols,
            ld,
        }
    }

    /// A dense `rows × cols` matrix.
    #[must_use]
    pub fn dense(data: &'a [f32], rows: usize, cols: usize) -> Self {
        Self::new(data, rows, cols, cols)
    }

    fn view(&self) -> Result<ArrayView2<'a, f32>, CpuError> {
        if self.ld < self.cols {
            return Err(CpuError::Shape(format!(
                "leading dimension {} under {} columns",
                self.ld, self.cols
            )));
        }
        ArrayView2::from_shape((self.rows, self.cols).strides((self.ld, 1)), self.data).map_err(
            |e| CpuError::Shape(format!("{}x{} (ld {}): {e}", self.rows, self.cols, self.ld)),
        )
    }
}

/// A writable row-major matrix, laid out as [`Mat`].
#[derive(Debug)]
pub struct MatMut<'a> {
    data: &'a mut [f32],
    rows: usize,
    cols: usize,
    ld: usize,
}

impl<'a> MatMut<'a> {
    /// `rows × cols` over `data` with leading dimension `ld`.
    #[must_use]
    pub fn new(data: &'a mut [f32], rows: usize, cols: usize, ld: usize) -> Self {
        Self {
            data,
            rows,
            cols,
            ld,
        }
    }

    /// A dense `rows × cols` matrix.
    #[must_use]
    pub fn dense(data: &'a mut [f32], rows: usize, cols: usize) -> Self {
        Self::new(data, rows, cols, cols)
    }

    fn view(&mut self) -> Result<ArrayViewMut2<'_, f32>, CpuError> {
        if self.ld < self.cols {
            return Err(CpuError::Shape(format!(
                "leading dimension {} under {} columns",
                self.ld, self.cols
            )));
        }
        let (rows, cols, ld) = (self.rows, self.cols, self.ld);
        ArrayViewMut2::from_shape((rows, cols).strides((ld, 1)), self.data)
            .map_err(|e| CpuError::Shape(format!("{rows}x{cols} (ld {ld}): {e}")))
    }
}

/// How `c` takes the product.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Beta {
    /// `c = a · b`; `c` is not read, so it needs no initial value.
    Overwrite,
    /// `c += a · b`.
    Accumulate,
}

impl Beta {
    fn factor(self) -> f32 {
        match self {
            Self::Overwrite => 0.0,
            Self::Accumulate => 1.0,
        }
    }
}

/// `c (m×n) ← a (m×k) · bᵀ`, with `b` as `n×k`: the layout of a linear layer's weight
/// (`[outputs][inputs]`) and of the keys of an attention head.
///
/// # Errors
///
/// [`CpuError::Shape`] when the operands do not agree (`a.cols == b.cols`, `c` is
/// `a.rows × b.rows`) or a buffer is too short for its view.
pub fn gemm_nt(a: Mat<'_>, b: Mat<'_>, mut c: MatMut<'_>, beta: Beta) -> Result<(), CpuError> {
    if a.cols != b.cols || c.rows != a.rows || c.cols != b.rows {
        return Err(CpuError::Shape(format!(
            "{}x{} · ({}x{})ᵀ into {}x{}",
            a.rows, a.cols, b.rows, b.cols, c.rows, c.cols
        )));
    }
    let (av, bv) = (a.view()?, b.view()?);
    let mut cv = c.view()?;
    general_mat_mul(1.0, &av, &bv.t(), beta.factor(), &mut cv);
    Ok(())
}

/// `c (m×n) ← a (m×k) · b (k×n)`: attention's probabilities times the values.
///
/// # Errors
///
/// [`CpuError::Shape`] when the operands do not agree (`a.cols == b.rows`, `c` is
/// `a.rows × b.cols`) or a buffer is too short for its view.
pub fn gemm_nn(a: Mat<'_>, b: Mat<'_>, mut c: MatMut<'_>, beta: Beta) -> Result<(), CpuError> {
    if a.cols != b.rows || c.rows != a.rows || c.cols != b.cols {
        return Err(CpuError::Shape(format!(
            "{}x{} · {}x{} into {}x{}",
            a.rows, a.cols, b.rows, b.cols, c.rows, c.cols
        )));
    }
    let (av, bv) = (a.view()?, b.view()?);
    let mut cv = c.view()?;
    general_mat_mul(1.0, &av, &bv, beta.factor(), &mut cv);
    Ok(())
}
