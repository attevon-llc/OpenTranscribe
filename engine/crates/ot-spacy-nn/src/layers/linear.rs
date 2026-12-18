//! thinc's `Linear` (`thinc/layers/linear.py`) and the affine part of `Softmax`
//! (`thinc/layers/softmax.py`, `normalize_outputs=False` at inference, so the logits are the
//! output).

use ndarray::{Array1, Array2, ArrayView2};

use crate::layers::gemm::affine;
use crate::thinc_bytes::Node;
use crate::{Error, Result};

/// `Y = X · Wᵀ + b`.
#[derive(Clone, Debug)]
pub(crate) struct Linear {
    w: Array2<f32>,
    b: Array1<f32>,
}

impl Linear {
    /// Builds the layer from a `linear` or `softmax` node.
    ///
    /// # Errors
    /// [`Error::Structure`] when `W` or `b` is missing or misshapen.
    pub(crate) fn from_node(node: &Node) -> Result<Self> {
        let n_o = node.dim("nO")?;
        let n_i = node.dim("nI")?;
        let w = node.param("W", &[n_o, n_i])?;
        let b = node.param("b", &[n_o])?;
        Ok(Self {
            w: Array2::from_shape_vec((n_o, n_i), w.data.clone())
                .map_err(|e| Error::Structure(e.to_string()))?,
            b: Array1::from_vec(b.data.clone()),
        })
    }

    /// Output width.
    #[must_use]
    pub(crate) fn n_out(&self) -> usize {
        self.w.nrows()
    }

    /// Input width.
    #[must_use]
    pub(crate) fn n_in(&self) -> usize {
        self.w.ncols()
    }

    /// Applies the layer to every row.
    #[must_use]
    pub(crate) fn forward(&self, x: ArrayView2<'_, f32>) -> Array2<f32> {
        affine(x, self.w.view(), self.b.view())
    }
}
