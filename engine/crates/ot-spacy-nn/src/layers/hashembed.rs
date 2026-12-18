//! thinc's `HashEmbed` (`thinc/layers/hashembed.py`).
//!
//! Each 64-bit key is hashed with the layer's seed into four 32-bit keys
//! (`crate::hash::murmurhash3_x86_128_uint64`), each taken modulo the table rows, and the four
//! rows are summed into a zeroed output in key order (`NumpyOps.gather_add`,
//! `cpu_kernels.hh:469-479`: one `saxpy` with alpha 1 per key).

use ndarray::Array2;

use crate::hash::murmurhash3_x86_128_uint64;
use crate::thinc_bytes::Node;
use crate::{Error, Result};

/// One hashed embedding table.
#[derive(Clone, Debug)]
pub(crate) struct HashEmbed {
    table: Array2<f32>,
    seed: u32,
    column: usize,
}

impl HashEmbed {
    /// Builds the layer from its `hashembed` node.
    ///
    /// # Errors
    /// [`Error::Structure`] when the node lacks its table, seed or column.
    pub(crate) fn from_node(node: &Node) -> Result<Self> {
        let rows = node.dim("nV")?;
        let width = node.dim("nO")?;
        let table = node.param("E", &[rows, width])?;
        let seed = u32::try_from(node.int_attr("seed")?)
            .map_err(|_| Error::Structure("hashembed seed out of range".into()))?;
        let column = usize::try_from(node.int_attr("column")?)
            .map_err(|_| Error::Structure("hashembed column out of range".into()))?;
        let table = Array2::from_shape_vec((rows, width), table.data.clone())
            .map_err(|e| Error::Structure(e.to_string()))?;
        Ok(Self {
            table,
            seed,
            column,
        })
    }

    /// The feature column this table reads.
    #[must_use]
    pub(crate) fn column(&self) -> usize {
        self.column
    }

    /// The output width.
    #[must_use]
    pub(crate) fn width(&self) -> usize {
        self.table.ncols()
    }

    /// Embeds one key per row.
    #[must_use]
    pub(crate) fn forward(&self, ids: &[u64]) -> Array2<f32> {
        let rows = self.table.nrows() as u64;
        let mut out = Array2::<f32>::zeros((ids.len(), self.width()));
        for (id, mut row) in ids.iter().zip(out.rows_mut()) {
            for key in murmurhash3_x86_128_uint64(*id, self.seed) {
                // `rows` is the table height, so the index fits in usize.
                let index = (u64::from(key) % rows) as usize;
                row += &self.table.row(index);
            }
        }
        out
    }
}
