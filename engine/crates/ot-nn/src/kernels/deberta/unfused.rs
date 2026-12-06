//! The unfused path's launch order around [`DebertaRel`]: the GEMM plans, the scratch between
//! the launches and their sequence (the parent module's docs).

use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream, CudaView, CudaViewMut};
use cudakit::{
    Error, Library, Matmul, MatmulCache, MatmulPlan, Operands, Output, Scale, check_len,
};

use super::{DebertaRel, row_stride};
use crate::kernels::NnRuntime;
use crate::reference::deberta::{DebertaAttention, RelScores};

/// The device buffers between the unfused path's launches, sized for one call shape.
#[derive(Debug)]
pub struct DebertaScratch {
    shape: DebertaAttention,
    scores: CudaSlice<f32>,
    c2p: CudaSlice<f32>,
    p2c: CudaSlice<f32>,
    probs: CudaSlice<u16>,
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

    /// Zeroed buffers for `shape`.
    ///
    /// # Errors
    ///
    /// The driver's allocation error.
    pub fn new(stream: &Arc<CudaStream>, shape: DebertaAttention) -> Result<Self, Error> {
        Self::with_capacity(stream, Self::needs(shape), shape)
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
        let [scores, terms] = Self::needs(shape);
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
    pub fn probs(&self) -> &CudaSlice<u16> {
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

/// The FP16 inputs of the unfused path: the fused projection `qkv` `[batch · seq, 3d]`, the
/// projected relative embeddings `pos_q` and `pos_k` `[2·span, d]`, the index table and the
/// item lengths.
#[derive(Debug, Clone, Copy)]
pub struct DebertaInputs<'a, 'b> {
    /// Q, K and V of every position.
    pub qkv: &'a CudaView<'b, u16>,
    /// `query_proj(rel_embeddings)`.
    pub pos_q: &'a CudaView<'b, u16>,
    /// `key_proj(rel_embeddings)`.
    pub pos_k: &'a CudaView<'b, u16>,
    /// `RelPositions::index_table(seq)`.
    pub index: &'a CudaView<'b, u32>,
    /// Item lengths.
    pub lens: &'a CudaView<'b, u32>,
}

/// The unfused disentangled attention: the GEMM plans (one per distinct shape, cached) and
/// [`DebertaRel`].
#[derive(Debug)]
pub struct DebertaUnfused {
    rel: DebertaRel,
    plans: MatmulCache,
}

impl DebertaUnfused {
    /// Loads the kernel and prepares cuBLASLt on the runtime's stream; plans are made on first
    /// use of a shape.
    ///
    /// # Errors
    ///
    /// As [`DebertaRel::load`]; cudakit's error when cuBLASLt cannot be loaded.
    pub fn load(runtime: &NnRuntime) -> Result<Self, Error> {
        runtime.gpu().prepare(Library::CublasLt)?;
        Ok(Self {
            rel: DebertaRel::load(runtime)?,
            plans: MatmulCache::new(None),
        })
    }

    /// Queues the context `[batch · seq, d]` (FP16, before the output projection) of `inputs`
    /// for the shape `scratch` was made for, in the order of the module docs.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match the shape; cudakit's matmul
    /// error; [`DebertaRel::launch`]'s.
    pub fn launch(
        &self,
        runtime: &NnRuntime,
        inputs: DebertaInputs<'_, '_>,
        scratch: &mut DebertaScratch,
        out: &mut CudaViewMut<'_, u16>,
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
        let (heads, span2, ld) = (rel.heads, rel.span2, row_stride(seq));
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
        let plan = |spec: Matmul| -> Result<Arc<MatmulPlan>, Error> { self.plans.plan(gpu, spec) };
        let f16 = Operands::F16;
        // q·kᵀ [seq][seq] (rows ld apart), q·pkᵀ and k·pqᵀ [seq][span2].
        let content = plan(
            Matmul::new(seq, seq, head_dim, f16)
                .transposed(false, true)
                .with_strides(Some(3 * d), Some(3 * d), Some(ld)),
        )?;
        let relative = plan(
            Matmul::new(seq, span2, head_dim, f16)
                .transposed(false, true)
                .with_strides(Some(3 * d), Some(d), None),
        )?;
        // P [seq][seq] (rows ld apart) · V [seq][head_dim] (rows 3d apart) into rows d apart.
        let context = plan(
            Matmul::new(seq, head_dim, seq, f16)
                .with_output(Output::F16)
                .with_strides(Some(ld), Some(3 * d), Some(d)),
        )?;
        // A head's rows of Q, K, V or of the relative projections: `rows` rows of `head_dim`.
        let span = |rows: usize, stride: usize| (rows - 1) * stride + head_dim;
        for g in 0..batch {
            for h in 0..heads {
                let gh = g * heads + h;
                let at = g * seq * 3 * d + h * head_dim;
                let q = inputs.qkv.slice(at..at + span(seq, 3 * d));
                let k = inputs.qkv.slice(at + d..at + d + span(seq, 3 * d));
                let pq = inputs
                    .pos_q
                    .slice(h * head_dim..h * head_dim + span(span2, d));
                let pk = inputs
                    .pos_k
                    .slice(h * head_dim..h * head_dim + span(span2, d));
                let mut scores = scratch
                    .scores
                    .slice_mut(gh * seq * ld..gh * seq * ld + (seq - 1) * ld + seq);
                gpu.matmul(&content, Scale::OVERWRITE, &q, &k, &mut scores)?;
                let terms = gh * seq * span2..(gh + 1) * seq * span2;
                let mut c2p = scratch.c2p.slice_mut(terms.clone());
                gpu.matmul(&relative, Scale::OVERWRITE, &q, &pk, &mut c2p)?;
                let mut p2c = scratch.p2c.slice_mut(terms);
                gpu.matmul(&relative, Scale::OVERWRITE, &k, &pq, &mut p2c)?;
            }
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
        for g in 0..batch {
            for h in 0..heads {
                let gh = g * heads + h;
                let p = scratch
                    .probs
                    .slice(gh * seq * ld..gh * seq * ld + (seq - 1) * ld + seq);
                let at = g * seq * 3 * d + 2 * d + h * head_dim;
                let v = inputs.qkv.slice(at..at + span(seq, 3 * d));
                let o = g * seq * d + h * head_dim;
                let mut ctx = out.slice_mut(o..o + span(seq, d));
                gpu.matmul(&context, Scale::OVERWRITE, &p, &v, &mut ctx)?;
            }
        }
        Ok(())
    }
}
