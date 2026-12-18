//! `NumpyOps.gemm(X, W, trans2=True)`: `Y = X · Wᵀ` in `f32`.
//!
//! thinc calls BLIS (`blis.py.gemm`, `numpy_ops.pyx:91-106`). BLIS's `sgemm` on x86-64 with
//! FMA accumulates each output element as one fused multiply-add chain over `k`, blocked into
//! panels of `KC = 256` whose partial results are added to `C` in order. `matrixmultiply` (the
//! crate behind `ndarray`'s `dot`, already in this workspace through speakrs) is modelled on
//! BLIS and uses the same scheme (`S_KC = 256`, FMA kernel selected at run time), so the
//! summation order matches without hand-written kernels or `unsafe`.

use ndarray::{Array2, ArrayView1, ArrayView2};

/// `X · Wᵀ` with `X` of shape `(m, k)` and `W` of shape `(n, k)`.
#[must_use]
pub(crate) fn matmul_nt(x: ArrayView2<'_, f32>, w: ArrayView2<'_, f32>) -> Array2<f32> {
    x.dot(&w.t())
}

/// `X · Wᵀ + b`, the bias added after the product as `Y += b` does in numpy.
#[must_use]
pub(crate) fn affine(
    x: ArrayView2<'_, f32>,
    w: ArrayView2<'_, f32>,
    b: ArrayView1<'_, f32>,
) -> Array2<f32> {
    let mut y = matmul_nt(x, w);
    y += &b;
    y
}
