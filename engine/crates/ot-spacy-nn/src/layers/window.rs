//! thinc's `expand_window` (`thinc/layers/expand_window.py`) via `NumpyOps.seq2col`
//! (`cpu_kernels.hh:355-422`) with no lengths: each row is concatenated with its `nW`
//! predecessors and successors, zeros past either end of the array.

use ndarray::{Array2, ArrayView2, s};

/// `seq2col(X, n_w)` over one contiguous array.
#[must_use]
pub(crate) fn seq2col(x: ArrayView2<'_, f32>, n_w: usize) -> Array2<f32> {
    let (rows, width) = x.dim();
    let n_f = 2 * n_w + 1;
    let mut out = Array2::<f32>::zeros((rows, n_f * width));
    for i in 0..rows {
        for f in 0..n_f {
            let Some(src) = (i + f).checked_sub(n_w) else {
                continue;
            };
            if src < rows {
                out.slice_mut(s![i, f * width..(f + 1) * width])
                    .assign(&x.row(src));
            }
        }
    }
    out
}
