//! thinc's `LayerNorm` (`thinc/layers/layernorm.py:17-60`) with numpy's float32 arithmetic.
//!
//! thinc computes `mu = X.mean(axis=1)`, `var = X.var(axis=1) + 1e-08`,
//! `Xhat = (X - mu) * var ** -0.5`, then `Xhat * G + b`, all in numpy `float32`:
//!
//! * the row sums are numpy's pairwise summation (`FLOAT_pairwise_sum`,
//!   `numpy/_core/src/umath/loops_utils.h.src`): for 8 to 128 elements, eight strided partial
//!   sums combined as `((r0+r1)+(r2+r3))+((r4+r5)+(r6+r7))`, the remainder added in order;
//! * the divisions by the count go through `float64` (numpy's `_mean`/`_var` divide by an
//!   `intp` count, which selects the `float64` loop, then cast back);
//! * `var ** -0.5` is libm's `powf` (numpy has no fast path for the exponent -0.5).
//!
//! Each of these was checked bit for bit against numpy 2.4.6 on 2,000 random rows of width 96.

use ndarray::{Array1, Array2, ArrayView1, ArrayView2};

use crate::Result;
use crate::thinc_bytes::Node;

/// One layer-norm layer.
#[derive(Clone, Debug)]
pub(crate) struct LayerNorm {
    g: Array1<f32>,
    b: Array1<f32>,
}

impl LayerNorm {
    /// Builds the layer from its `layernorm` node.
    ///
    /// # Errors
    /// [`crate::Error::Structure`] when `G` or `b` is missing or misshapen.
    pub(crate) fn from_node(node: &Node) -> Result<Self> {
        let n = node.dim("nI")?;
        Ok(Self {
            g: Array1::from_vec(node.param("G", &[n])?.data.clone()),
            b: Array1::from_vec(node.param("b", &[n])?.data.clone()),
        })
    }

    /// Normalises every row.
    #[must_use]
    pub(crate) fn forward(&self, x: ArrayView2<'_, f32>) -> Array2<f32> {
        let mut out = x.to_owned();
        for mut row in out.rows_mut() {
            let count = row.len() as f64;
            let mu = (f64::from(pairwise_sum(row.view())) / count) as f32;
            let sq: Vec<f32> = row.iter().map(|v| (v - mu) * (v - mu)).collect();
            let var = (f64::from(pairwise_sum(ArrayView1::from(&sq))) / count) as f32;
            let scale = (var + 1e-08_f32).powf(-0.5);
            for ((v, g), b) in row.iter_mut().zip(&self.g).zip(&self.b) {
                *v = (*v - mu) * scale * g + b;
            }
        }
        out
    }
}

/// numpy's `FLOAT_pairwise_sum` for a contiguous run, starting from the add identity.
pub(crate) fn pairwise_sum(values: ArrayView1<'_, f32>) -> f32 {
    0.0 + pairwise(
        values
            .as_slice()
            .map_or_else(|| values.to_vec(), <[f32]>::to_vec)
            .as_slice(),
    )
}

fn pairwise(a: &[f32]) -> f32 {
    const BLOCK: usize = 128;
    let n = a.len();
    if n < 8 {
        let mut res = -0.0_f32;
        for v in a {
            res += v;
        }
        res
    } else if n <= BLOCK {
        let mut r = [0.0_f32; 8];
        r.copy_from_slice(&a[..8]);
        let whole = n - n % 8;
        let mut i = 8;
        while i < whole {
            for (j, acc) in r.iter_mut().enumerate() {
                *acc += a[i + j];
            }
            i += 8;
        }
        let mut res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for v in &a[whole..] {
            res += v;
        }
        res
    } else {
        let half = (n / 2) - (n / 2) % 8;
        pairwise(&a[..half]) + pairwise(&a[half..])
    }
}
