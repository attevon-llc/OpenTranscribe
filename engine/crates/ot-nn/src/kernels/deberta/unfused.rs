//! The unfused path's launch order around [`DebertaRel`]: the GEMM plans, the scratch between
//! the launches and their sequence (the parent module's docs).

use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream, CudaView, CudaViewMut};
use cudakit::{Error, Library, check_len};

use super::strided::{self, Strided};
use super::{DebertaRel, row_stride};
use crate::kernels::{Act, NnRuntime};
use crate::reference::deberta::{DebertaAttention, RelScores};

/// The device buffers between the unfused path's launches, sized for one call shape; the
/// probabilities are FP16 (`T = u16`) or FP32 (the FP32 mode).
#[derive(Debug)]
pub struct DebertaScratch<T = u16> {
    shape: DebertaAttention,
    scores: CudaSlice<f32>,
    c2p: CudaSlice<f32>,
    p2c: CudaSlice<f32>,
    probs: CudaSlice<T>,
}

impl DebertaScratch {
    /// Elements `shape` needs: `[scores and probabilities, each of c2p and p2c]`.
    #[must_use]
    pub fn needs(shape: DebertaAttention) -> [usize; 2] {
        let RelScores {
            batch,
            heads,
            seq,
            span2,
            ..
        } = shape.scores();
        let rows = batch * heads * seq;
        [rows * row_stride(seq), rows * span2]
    }
}

impl<T: Act> DebertaScratch<T> {
    /// Zeroed buffers for `shape`.
    ///
    /// # Errors
    ///
    /// The driver's allocation error.
    pub fn new(stream: &Arc<CudaStream>, shape: DebertaAttention) -> Result<Self, Error> {
        Self::with_capacity(stream, DebertaScratch::needs(shape), shape)
    }

    /// Zeroed buffers of `capacity` elements ([`Self::needs`]), for `shape` first and later for
    /// any shape that fits ([`Self::reshape`]): one allocation serves every chunk of an
    /// encoder's passes.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] when `shape` does not fit `capacity`; the driver's allocation
    /// error.
    pub fn with_capacity(
        stream: &Arc<CudaStream>,
        capacity: [usize; 2],
        shape: DebertaAttention,
    ) -> Result<Self, Error> {
        let [scores, terms] = capacity.map(|n| n.max(1));
        let mut scratch = Self {
            shape,
            scores: stream.alloc_zeros(scores)?,
            c2p: stream.alloc_zeros(terms)?,
            p2c: stream.alloc_zeros(terms)?,
            probs: stream.alloc_zeros(scores)?,
        };
        scratch.reshape(shape)?;
        Ok(scratch)
    }

    /// Makes the buffers serve `shape` from the next [`DebertaUnfused::launch`] on; the
    /// addresses do not change, so a captured graph of an earlier shape stays valid.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] when `shape` needs more than the buffers hold.
    pub fn reshape(&mut self, shape: DebertaAttention) -> Result<(), Error> {
        let [scores, terms] = DebertaScratch::needs(shape);
        check_len_at_most("deberta scratch scores", scores, self.scores.len())?;
        check_len_at_most("deberta scratch terms", terms, self.c2p.len())?;
        self.shape = shape;
        Ok(())
    }

    /// The call shape these buffers are for.
    #[must_use]
    pub fn shape(&self) -> DebertaAttention {
        self.shape
    }

    /// The probabilities of the last call, `[batch][heads][seq][row_stride(seq)]`; for the
    /// kernel leg.
    #[must_use]
    pub fn probs(&self) -> &CudaSlice<T> {
        &self.probs
    }
}

/// [`Error::BufferLength`] when `need` exceeds `held`.
fn check_len_at_most(context: &'static str, need: usize, held: usize) -> Result<(), Error> {
    if need > held {
        return Err(Error::BufferLength {
            context,
            expected: need,
            actual: held,
        });
    }
    Ok(())
}

/// The inputs of the unfused path, FP16 (`T = u16`) or FP32 (the FP32 mode): the fused
/// projection `qkv` `[batch · seq, 3d]`, the projected relative embeddings `pos_q` and `pos_k`
/// `[2·span, d]`, the index table and the item lengths.
#[derive(Debug, Clone, Copy)]
pub struct DebertaInputs<'a, 'b, T = u16> {
    /// Q, K and V of every position.
    pub qkv: &'a CudaView<'b, T>,
    /// `query_proj(rel_embeddings)`.
    pub pos_q: &'a CudaView<'b, T>,
    /// `key_proj(rel_embeddings)`.
    pub pos_k: &'a CudaView<'b, T>,
    /// `RelPositions::index_table(seq)`.
    pub index: &'a CudaView<'b, u32>,
    /// Item lengths.
    pub lens: &'a CudaView<'b, u32>,
}

/// The unfused disentangled attention: four strided-batched products a launch order step
/// (module `strided`) around [`DebertaRel`].
#[derive(Debug)]
pub struct DebertaUnfused {
    rel: DebertaRel,
}

impl DebertaUnfused {
    /// Loads the kernel and prepares cuBLAS on the runtime's stream.
    ///
    /// # Errors
    ///
    /// As [`DebertaRel::load`]; cudakit's error when cuBLAS cannot be loaded.
    pub fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        runtime.gpu().prepare(Library::Cublas)?;
        Ok(Self {
            rel: DebertaRel::load(runtime)?,
        })
    }

    /// Queues the context `[batch · seq, d]` (before the output projection, in the precision
    /// of `T`) of `inputs` for the shape `scratch` was made for, in the order of the module
    /// docs.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match the shape; cuBLAS's error;
    /// [`DebertaRel::launch`]'s.
    pub fn launch<T: Act>(
        &self,
        runtime: &NnRuntime,
        inputs: DebertaInputs<'_, '_, T>,
        scratch: &mut DebertaScratch<T>,
        out: &mut CudaViewMut<'_, T>,
    ) -> Result<(), Error> {
        let shape = scratch.shape;
        let DebertaAttention {
            batch,
            seq,
            d,
            head_dim,
            ..
        } = shape;
        let rel = shape.scores();
        let (span2, ld) = (rel.span2, row_stride(seq));
        if head_dim == 0 || !d.is_multiple_of(head_dim) || !head_dim.is_multiple_of(8) {
            return Err(Error::BufferLength {
                context: "deberta head width, a multiple of 8 dividing d",
                expected: 64,
                actual: head_dim,
            });
        }
        check_len("deberta qkv", batch * seq * 3 * d, inputs.qkv.len())?;
        check_len("deberta pos_q", span2 * d, inputs.pos_q.len())?;
        check_len("deberta pos_k", span2 * d, inputs.pos_k.len())?;
        check_len("deberta out", batch * seq * d, out.len())?;
        if batch == 0 || seq == 0 {
            return Ok(());
        }
        let gpu = runtime.gpu();
        let batching = Batching::new(shape);
        let [content, relative, context] = batching.products();
        for o in 0..batching.outer {
            let at = batching.at(o);
            let q = (inputs.qkv, batching.qkv(at));
            let k = (inputs.qkv, batching.qkv(at) + d);
            let scores = batching.matrix(at, seq * ld);
            strided::gemm(gpu, content, q, k, (&mut scratch.scores, scores))?;
            let terms = batching.matrix(at, seq * span2);
            let pk = (inputs.pos_k, batching.pos(at));
            strided::gemm(gpu, relative, q, pk, (&mut scratch.c2p, terms))?;
            let pq = (inputs.pos_q, batching.pos(at));
            strided::gemm(gpu, relative, k, pq, (&mut scratch.p2c, terms))?;
        }
        // The buffers may be larger than this shape (`reshape`): the kernel sees exactly its own.
        let [n_scores, n_terms] = DebertaScratch::needs(shape);
        self.rel.launch(
            runtime.stream(),
            (
                (
                    &scratch.scores.slice(..n_scores),
                    &scratch.c2p.slice(..n_terms),
                    &scratch.p2c.slice(..n_terms),
                ),
                inputs.index,
                inputs.lens,
            ),
            &mut scratch.probs.slice_mut(..n_scores),
            rel,
        )?;
        for o in 0..batching.outer {
            let at = batching.at(o);
            let p = (&scratch.probs, batching.matrix(at, seq * ld));
            let v = (inputs.qkv, batching.qkv(at) + 2 * d);
            strided::gemm(gpu, context, p, v, (out, batching.context(at)))?;
        }
        Ok(())
    }
}

/// How one call's products are batched: one call per item over its heads, or per head over
/// the items, whichever makes fewer calls. Both are uniform strides (`pos_q` and `pos_k` are
/// shared by the items: stride 0).
struct Batching {
    shape: DebertaAttention,
    heads: usize,
    span2: usize,
    ld: usize,
    over_items: bool,
    /// Calls per product.
    outer: usize,
    /// Products per call.
    count: usize,
}

impl Batching {
    fn new(shape: DebertaAttention) -> Self {
        let rel = shape.scores();
        let over_items = shape.batch > rel.heads;
        let (outer, count) = if over_items {
            (rel.heads, shape.batch)
        } else {
            (shape.batch, rel.heads)
        };
        Self {
            shape,
            heads: rel.heads,
            span2: rel.span2,
            ld: row_stride(shape.seq),
            over_items,
            outer,
            count,
        }
    }

    /// `(item, head)` of call `o`'s first product.
    fn at(&self, o: usize) -> (usize, usize) {
        if self.over_items { (0, o) } else { (o, 0) }
    }

    /// Q of `(g, h)` in the fused projection (K is `d` later, V `2d`).
    fn qkv(&self, (g, h): (usize, usize)) -> usize {
        g * self.shape.seq * 3 * self.shape.d + h * self.shape.head_dim
    }

    /// Head `h`'s columns of `pos_q` and `pos_k`.
    fn pos(&self, (_, h): (usize, usize)) -> usize {
        h * self.shape.head_dim
    }

    /// The `(g, h)` matrix of a scratch buffer holding `size` elements per matrix.
    fn matrix(&self, (g, h): (usize, usize), size: usize) -> usize {
        (g * self.heads + h) * size
    }

    /// Head `h`'s columns of item `g` in the context.
    fn context(&self, (g, h): (usize, usize)) -> usize {
        g * self.shape.seq * self.shape.d + h * self.shape.head_dim
    }

    /// `q·kᵀ` (`[seq][seq]`, rows `ld` apart), `q·pkᵀ` / `k·pqᵀ` (`[seq][span2]`) and `P·V`
    /// (`[seq][head_dim]` into rows `d` apart).
    fn products(&self) -> [Strided; 3] {
        let DebertaAttention {
            seq, d, head_dim, ..
        } = self.shape;
        let (heads, span2, ld) = (self.heads, self.span2, self.ld);
        // Between consecutive products: Q, K and V; pos_q and pos_k; scores; c2p and p2c;
        // the context.
        let [qkv, pos, scores, terms, ctx] = if self.over_items {
            [
                seq * 3 * d,
                0,
                heads * seq * ld,
                heads * seq * span2,
                seq * d,
            ]
        } else {
            [head_dim, head_dim, seq * ld, seq * span2, head_dim]
        };
        let spec = |m, n, k, trans_b, ld: [usize; 3], stride: [usize; 3]| Strided {
            m,
            n,
            k,
            trans_b,
            ld,
            stride,
            count: self.count,
        };
        [
            spec(
                seq,
                seq,
                head_dim,
                true,
                [3 * d, 3 * d, ld],
                [qkv, qkv, scores],
            ),
            spec(
                seq,
                span2,
                head_dim,
                true,
                [3 * d, d, span2],
                [qkv, pos, terms],
            ),
            spec(
                seq,
                head_dim,
                seq,
                false,
                [ld, 3 * d, d],
                [scores, qkv, ctx],
            ),
        ]
    }
}
