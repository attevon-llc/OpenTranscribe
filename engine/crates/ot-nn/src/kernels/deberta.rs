//! DeBERTa-v2's unfused disentangled attention on the device: the `nattn_deberta_rel` launcher
//! (`DebertaRel`) and the launch order around it ([`DebertaUnfused`]). Host reference:
//! [`crate::reference::deberta`].
//!
//! Per item `g` and head `h` (`transformers` 5.10.4 `DisentangledSelfAttention` with shared
//! keys, `pos_att_type = [p2c, c2p]`):
//!
//! 1. content `q·kᵀ`, c2p `q·pkᵀ` and p2c `k·pqᵀ`: strided-batched cuBLAS products (module
//!    `strided`, one call per item over its heads or per head over the items) with FP16 operands
//!    and FP32 output, reading Q, K and V straight from the fused projection
//!    `[batch · seq, 3d]` (row stride `3d`) and `pk`, `pq` from the `[2·span, d]` projections of
//!    the normalised relative embeddings;
//! 2. `nattn_deberta_rel` over every item and head: the gathers, `1 / sqrt(3 · head_dim)`, the
//!    mask and the row softmax into FP16 probabilities (FP32 in the FP32 mode, whose products
//!    all take FP32 operands) (the softmax stays in this kernel until
//!    `wenc_softmax_rows` from the Whisper kernels);
//! 3. `P · V`: the same batching with FP16 output, each head writing its columns of the
//!    context `[batch · seq, d]` (row stride `d`).
//!
//! The score and probability rows are `row_stride` apart so every `(item, head)` matrix starts
//! on a 16-byte boundary.

mod strided;
mod unfused;

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len};
use ot_whisper::kernels::launch::u32_of;

use super::{Act, NnKernels, NnRuntime};
use crate::reference::deberta::RelScores;

pub use unfused::{DebertaInputs, DebertaScratch, DebertaUnfused};

/// The entry point, FP16 probabilities.
pub(crate) const REL: &str = "nattn_deberta_rel";

/// The entry point, FP32 probabilities (the FP32 mode).
pub(crate) const REL_F32: &str = "nattn_deberta_rel_f32";

/// Most positions per item: the kernel's shared row (`MAX_SEQ`).
pub const MAX_SEQ: usize = 1024;

/// Threads per block of `nattn_deberta_rel`.
const THREADS: u32 = 128;

/// Elements between rows of the content scores and the probabilities: `seq` rounded up to 8,
/// so a matrix of `seq` such rows starts 16-byte aligned in FP32 and FP16 alike.
#[must_use]
pub(crate) const fn row_stride(seq: usize) -> usize {
    seq.next_multiple_of(8)
}

/// `nattn_deberta_rel` and `nattn_deberta_rel_f32`, loaded. sm_80 and newer, as the rest of
/// its area.
#[derive(Debug)]
pub(crate) struct DebertaRel {
    function: CudaFunction,
    function_f32: CudaFunction,
}

/// The FP32 inputs of `nattn_deberta_rel`: content scores `[batch][heads][seq][row_stride]`,
/// `c2p` and `p2c` `[batch][heads][seq][span2]`.
pub(crate) type RelTerms<'a, 'b> = (
    &'a CudaView<'b, f32>,
    &'a CudaView<'b, f32>,
    &'a CudaView<'b, f32>,
);

impl DebertaRel {
    /// Loads the entries from the `nattn` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or the device is older than sm_80.
    pub(crate) fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(NnKernels::Attn)?;
        Ok(Self {
            function: kernels.function(REL)?,
            function_f32: kernels.function(REL_F32)?,
        })
    }

    /// Queues the probabilities `[batch][heads][seq][row_stride(seq)]` (FP16, or FP32 for an
    /// `f32` buffer) of the terms,
    /// with `index` the `[2·seq - 1]` table of
    /// [`RelPositions::index_table`](crate::reference::deberta::RelPositions::index_table) and
    /// `lens` the item lengths.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for `seq` above [`MAX_SEQ`], a `span2` that is not a positive
    /// multiple of 4, or a buffer that does not match the shape; a launch error.
    pub(crate) fn launch<T: Act>(
        &self,
        stream: &CudaStream,
        ((scores, c2p, p2c), index, lens): (
            RelTerms<'_, '_>,
            &CudaView<'_, u32>,
            &CudaView<'_, u32>,
        ),
        probs: &mut CudaViewMut<'_, T>,
        shape: RelScores,
    ) -> Result<(), Error> {
        let RelScores {
            batch,
            heads,
            seq,
            span2,
            scale,
        } = shape;
        if seq > MAX_SEQ {
            return Err(Error::BufferLength {
                context: "nattn_deberta_rel positions, at most 1024",
                expected: MAX_SEQ,
                actual: seq,
            });
        }
        if span2 == 0 || !span2.is_multiple_of(4) {
            return Err(Error::BufferLength {
                context: "nattn_deberta_rel relative rows, a positive multiple of 4",
                expected: span2.next_multiple_of(4).max(4),
                actual: span2,
            });
        }
        let ld = row_stride(seq);
        let rows = batch * heads * seq;
        check_len("nattn_deberta_rel scores", rows * ld, scores.len())?;
        check_len("nattn_deberta_rel c2p", rows * span2, c2p.len())?;
        check_len("nattn_deberta_rel p2c", rows * span2, p2c.len())?;
        check_len("nattn_deberta_rel index", (2 * seq).max(1) - 1, index.len())?;
        check_len("nattn_deberta_rel lens", batch, lens.len())?;
        check_len("nattn_deberta_rel probs", rows * ld, probs.len())?;
        if rows == 0 {
            return Ok(());
        }
        let lengths = [scores, c2p, p2c].map(|v| v.len() as u64);
        let (index_len, lens_len, probs_len) =
            (index.len() as u64, lens.len() as u64, probs.len() as u64);
        let (heads32, seq32, ld32, span32) = (
            u32_of("heads", heads)?,
            u32_of("seq", seq)?,
            u32_of("row stride", ld)?,
            u32_of("span2", span2)?,
        );
        let grid = LaunchConfig {
            grid_dim: (seq32, heads32, u32_of("items", batch)?),
            block_dim: (THREADS, 1, 1),
            shared_mem_bytes: 0,
        };
        let function = if T::FP32 {
            &self.function_f32
        } else {
            &self.function
        };
        let mut launch = stream.launch_builder(function);
        launch
            .arg(scores)
            .arg(&lengths[0])
            .arg(c2p)
            .arg(&lengths[1])
            .arg(p2c)
            .arg(&lengths[2])
            .arg(index)
            .arg(&index_len)
            .arg(lens)
            .arg(&lens_len)
            .arg(probs)
            .arg(&probs_len)
            .arg(&heads32)
            .arg(&seq32)
            .arg(&ld32)
            .arg(&span32)
            .arg(&scale);
        // SAFETY: `nattn_deberta_rel(scores: &[f32], c2p: &[f32], p2c: &[f32], index: &[u32],
        // lens: &[u32], probs: DisjointSlice<T>, heads: u32, seq: u32, ld: u32, span2: u32,
        // scale: f32)`, each slice as pointer and u64 length; every buffer was checked against
        // the shape above, `seq <= MAX_SEQ` (its static shared row), the kernel clamps each
        // index entry below `span2` and each length to `seq`, and the grid is
        // `(seq, heads, batch)` with a multiple of 32 threads.
        unsafe { launch.launch(grid) }?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::row_stride;

    #[test]
    fn rows_are_16_byte_aligned_in_both_precisions() {
        for seq in [1, 7, 8, 9, 72, 511, 512] {
            let ld = row_stride(seq);
            assert!(ld >= seq && ld < seq + 8);
            // An (item, head) matrix is `seq` rows of `ld`.
            assert_eq!((seq * ld * 2) % 16, 0, "FP16 at {seq}");
            assert_eq!((seq * ld * 4) % 16, 0, "FP32 at {seq}");
        }
    }
}
