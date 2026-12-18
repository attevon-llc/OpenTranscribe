//! thinc's `Maxout` (`thinc/layers/maxout.py`): `X · Wᵀ + b` over `nO * nP` outputs, then the
//! largest of each output's `nP` pieces (`cpu_maxout`, `cpu_kernels.hh`).

use ndarray::{Array1, Array2, ArrayView2};

use crate::layers::gemm::affine;
use crate::thinc_bytes::Node;
use crate::{Error, Result};

/// One maxout layer.
#[derive(Clone, Debug)]
pub(crate) struct Maxout {
    w: Array2<f32>,
    b: Array1<f32>,
    n_o: usize,
    n_p: usize,
}

impl Maxout {
    /// Builds the layer from its `maxout` node (`W` is `(nO, nP, nI)`, `b` is `(nO, nP)`).
    ///
    /// # Errors
    /// [`Error::Structure`] when a parameter is missing or misshapen.
    pub(crate) fn from_node(node: &Node) -> Result<Self> {
        let n_o = node.dim("nO")?;
        let n_p = node.dim("nP")?;
        let n_i = node.dim("nI")?;
        let w = node.param("W", &[n_o, n_p, n_i])?;
        let b = node.param("b", &[n_o, n_p])?;
        Ok(Self {
            w: Array2::from_shape_vec((n_o * n_p, n_i), w.data.clone())
                .map_err(|e| Error::Structure(e.to_string()))?,
            b: Array1::from_vec(b.data.clone()),
            n_o,
            n_p,
        })
    }

    /// Input width.
    #[must_use]
    pub(crate) fn n_in(&self) -> usize {
        self.w.ncols()
    }

    /// Output width.
    #[must_use]
    pub(crate) fn n_out(&self) -> usize {
        self.n_o
    }

    /// Applies the layer to every row.
    #[must_use]
    pub(crate) fn forward(&self, x: ArrayView2<'_, f32>) -> Array2<f32> {
        let pieces = affine(x, self.w.view(), self.b.view());
        let mut out = Array2::<f32>::zeros((x.nrows(), self.n_o));
        for (src, mut dst) in pieces.rows().into_iter().zip(out.rows_mut()) {
            for (o, value) in dst.iter_mut().enumerate() {
                let group = src.slice(ndarray::s![o * self.n_p..(o + 1) * self.n_p]);
                *value = max_first(group.iter().copied());
            }
        }
        out
    }
}

/// The largest value, scanning left to right with a strict comparison as `cpu_maxout` does.
pub(crate) fn max_first(mut values: impl Iterator<Item = f32>) -> f32 {
    let Some(mut best) = values.next() else {
        return 0.0;
    };
    for v in values {
        if v > best {
            best = v;
        }
    }
    best
}
