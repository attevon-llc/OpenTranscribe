//! The one transient activation arena every encoder on a GPU shares (plan section 6).
//!
//! Weights stay resident per model; activations do not. The `Text` and gender executors run one
//! encoder pass at a time per stream, so one set of buffers sized for the largest pass of any
//! loaded model serves them all, and the governor leases it once (plan section 6: "Shared
//! encoder arena ... 0.50 GB"). Its size is the elementwise maximum of the loaded models'
//! [`ArenaSizes`], each the maximum over every pass shape the model may run
//! ([`crate::runner::Programs::arena_sizes`]), so a pass never outgrows it.
//!
//! Loading a model whose passes need more grows the arena: new buffers, a new
//! [`DeviceArena::generation`], and every graph recorded against the old buffers is dropped
//! before its next launch ([`crate::graph::GraphSlots`]).

use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream};
use ot_nn::kernels::deberta::DebertaScratch;
use ot_nn::reference::deberta::{DebertaAttention, RelPositions};

use crate::program::{ArenaSizes, Buf};

/// The arena budget of plan section 6 for every encoder on one GPU, in bytes.
pub const BUDGET_BYTES: usize = 512 << 20;

/// The arena's device buffers.
#[derive(Debug)]
pub struct DeviceArena {
    sizes: ArenaSizes,
    generation: u64,
    pub(crate) half: [CudaSlice<u16>; 4],
    /// The same four buffers in FP32, for models in the FP32 mode (empty until one loads).
    pub(crate) single: [CudaSlice<f32>; 4],
    pub(crate) float: [CudaSlice<f32>; 2],
    pub(crate) ids: CudaSlice<i32>,
    pub(crate) types: CudaSlice<i32>,
    pub(crate) lens: CudaSlice<u32>,
    /// A length of 1 per row: CLS pooling through the masked mean.
    pub(crate) ones: CudaSlice<u32>,
    /// DeBERTa-v2's disentangled scratch, when a loaded model needs it ([`ArenaSizes::rel`]).
    pub(crate) rel: Option<DebertaScratch>,
    /// The disentangled scratch of the FP32 mode (FP32 probabilities, [`ArenaSizes::rel32`]).
    pub(crate) rel32: Option<DebertaScratch<f32>>,
}

/// The shape a fresh scratch is set to before its first chunk reshapes it: no rows.
const NO_ROWS: DebertaAttention = DebertaAttention {
    batch: 0,
    seq: 0,
    d: 0,
    head_dim: 1,
    positions: RelPositions::DEBERTA_V3,
};

/// `n` zeroed values, at least one (a zero-length allocation has no address to capture).
fn zeros<T: cudakit::cudarc::driver::DeviceRepr + cudakit::cudarc::driver::ValidAsZeroBits>(
    stream: &Arc<CudaStream>,
    n: usize,
) -> Result<CudaSlice<T>, cudakit::Error> {
    Ok(stream.alloc_zeros(n.max(1))?)
}

impl DeviceArena {
    /// Buffers of `sizes` on `stream`.
    ///
    /// # Errors
    ///
    /// cudakit's error when an allocation or copy fails.
    pub fn new(stream: &Arc<CudaStream>, sizes: ArenaSizes) -> Result<Self, cudakit::Error> {
        let [x, dx, mid, wide] = sizes.half;
        let [x32, dx32, mid32, wide32] = sizes.single;
        let [f0, f1] = sizes.float;
        let mut ones = zeros(stream, sizes.rows)?;
        stream.memcpy_htod(&vec![1u32; sizes.rows.max(1)], &mut ones)?;
        Ok(Self {
            sizes,
            generation: 0,
            half: [
                zeros(stream, x)?,
                zeros(stream, dx)?,
                zeros(stream, mid)?,
                zeros(stream, wide)?,
            ],
            single: [
                zeros(stream, x32)?,
                zeros(stream, dx32)?,
                zeros(stream, mid32)?,
                zeros(stream, wide32)?,
            ],
            float: [zeros(stream, f0)?, zeros(stream, f1)?],
            ids: zeros(stream, sizes.tokens)?,
            types: zeros(stream, sizes.tokens)?,
            lens: zeros(stream, sizes.rows)?,
            ones,
            rel: if sizes.rel == [0, 0] {
                None
            } else {
                Some(DebertaScratch::with_capacity(stream, sizes.rel, NO_ROWS)?)
            },
            rel32: if sizes.rel32 == [0, 0] {
                None
            } else {
                Some(DebertaScratch::with_capacity(stream, sizes.rel32, NO_ROWS)?)
            },
        })
    }

    /// Grows the arena to hold `need` as well. Returns whether it grew (new buffers, a new
    /// generation).
    ///
    /// # Errors
    ///
    /// cudakit's error when an allocation fails; the old buffers are kept then.
    pub fn reserve(
        &mut self,
        stream: &Arc<CudaStream>,
        need: ArenaSizes,
    ) -> Result<bool, cudakit::Error> {
        if self.sizes.holds(&need) {
            return Ok(false);
        }
        let generation = self.generation + 1;
        *self = Self::new(stream, self.sizes.max(need))?;
        self.generation = generation;
        Ok(true)
    }

    /// The current buffers' generation.
    #[must_use]
    pub fn generation(&self) -> u64 {
        self.generation
    }

    /// The buffer sizes.
    #[must_use]
    pub fn sizes(&self) -> ArenaSizes {
        self.sizes
    }

    /// Device bytes held.
    #[must_use]
    pub fn bytes(&self) -> usize {
        self.sizes.bytes()
    }
}

/// The position of `buf` in `set` ([`Buf::HALF`] or [`Buf::FLOAT`]).
pub(crate) fn index(set: &[Buf], buf: Buf) -> Option<usize> {
    set.iter().position(|b| *b == buf)
}

/// Mutable references to two distinct elements.
pub(crate) fn split<T>(items: &mut [T], a: usize, b: usize) -> Option<(&mut T, &mut T)> {
    if a == b {
        return None;
    }
    let (lo, hi) = items.split_at_mut(a.max(b));
    let (low, high) = (lo.get_mut(a.min(b))?, hi.first_mut()?);
    Some(if a < b { (low, high) } else { (high, low) })
}

#[cfg(test)]
mod tests {
    use super::{BUDGET_BYTES, split};
    use crate::program::ArenaSizes;

    #[test]
    fn split_returns_the_pair_in_the_order_asked() {
        let mut v = [1, 2, 3];
        assert_eq!(split(&mut v, 2, 0).map(|(a, b)| (*a, *b)), Some((3, 1)));
        assert_eq!(split(&mut v, 0, 1).map(|(a, b)| (*a, *b)), Some((1, 2)));
        assert!(split(&mut v, 1, 1).is_none());
    }

    #[test]
    fn the_largest_bert_family_pass_fits_the_budget() {
        // bge-reranker-v2-m3 (XLM-R large: d 1024, MLP 4096) at 8,192 tokens is the largest pass
        // of the plan's BERT-family models (section 3.1, row 13).
        let tokens = crate::graph::MAX_PASS_TOKENS;
        let sizes = ArenaSizes {
            rel: [0, 0],
            rel32: [0, 0],
            single: [0; 4],
            half: [tokens * 1024, tokens * 1024, tokens * 1024, tokens * 4096],
            float: [64 * 1024, 64 * 1024],
            tokens,
            rows: 64,
        };
        assert!(sizes.bytes() <= BUDGET_BYTES, "{}", sizes.bytes());
    }
}
