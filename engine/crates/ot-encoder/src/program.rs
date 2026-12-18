//! A device pass as data: the operations, the arena regions they read and write, and what the
//! host reads back.
//!
//! [`crate::families`] and [`crate::heads::device`] write a [`Program`] for a model and a
//! [`PassKey`]; an `Executor` runs it. The CUDA executor launches each [`Op`] on the `nn` and
//! Whisper kernels or as a cuBLASLt product (and records the whole pass as one CUDA graph); the
//! emulator ([`crate::emulate`]) runs the same program on the host with the kernels' host
//! references. Writing the pass once as data is what lets the CPU tests check its bookkeeping
//! (which buffer, how long, which weight, in which order) against the host reference model with
//! no GPU: a wrong region or a swapped residual shows up as a wrong hidden state.
//!
//! Every region starts at its buffer's first element, so every product operand starts on the
//! allocation's 16-byte boundary that cuBLASLt plans require (cudakit `MATMUL_ALIGNMENT`).

use ot_nn::kernels::deberta::DebertaScratch;
use ot_nn::reference::deberta::{DebertaAttention, RelPositions};

use crate::batch::TokenBatch;
use crate::error::EncoderError;
use crate::graph::PassKey;
use crate::head::DenseActivation;
use crate::reference::Stages;

/// Where a model's activations live and its products round.
///
/// - [`Precision::Fp16`]: the device default. Weights and the four activation buffers
///   (`Buf::HALF`) are FP16, products accumulate in FP32 and round once.
/// - [`Precision::Fp32`]: the FP32 mode (GLiNER-PII's backbone by default). The same
///   program runs with FP32 weights and FP32 activation buffers, FP32 products (TF32 off) and
///   the FP32 entries of the kernels; in the host emulation ([`crate::emulate`]) nothing is
///   rounded, its oracle mode. A family the mode does not cover is refused at load.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Precision {
    /// FP16 storage, FP32 accumulation.
    #[default]
    Fp16,
    /// FP32 storage and arithmetic.
    Fp32,
}

/// The arena buffers a program uses: four of activations (FP16, or FP32 in
/// [`Precision::Fp32`]), two of FP32 head values.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Buf {
    /// The residual stream and each layer's output, `[tokens][d]`.
    X,
    /// The branch: the attention projection, then the next norm, `[tokens][d]`.
    Dx,
    /// The attention output and the pooled first tokens, `[tokens][d]`.
    Mid,
    /// The fused QKV and the MLP hidden layer, `[tokens][max(3d, ffn)]`.
    Wide,
    /// FP32: logits, pooled embeddings.
    F0,
    /// FP32: activated scores, a `Dense` layer's output.
    F1,
}

impl Buf {
    /// The FP16 buffers, in arena order.
    pub(crate) const HALF: [Self; 4] = [Self::X, Self::Dx, Self::Mid, Self::Wide];
    /// The FP32 buffers, in arena order.
    pub(crate) const FLOAT: [Self; 2] = [Self::F0, Self::F1];

    /// Whether the buffer holds FP32 values (else FP16).
    #[must_use]
    pub(crate) fn is_f32(self) -> bool {
        matches!(self, Self::F0 | Self::F1)
    }
}

/// The first `len` elements of a buffer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Region {
    /// The buffer.
    pub buf: Buf,
    /// Elements.
    pub len: usize,
}

impl Region {
    /// `len` elements of `buf`.
    #[must_use]
    pub(crate) fn new(buf: Buf, len: usize) -> Self {
        Self { buf, len }
    }
}

/// A linear layer's operands: `y[rows][outputs] = x[rows][inputs] · wᵀ + b`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Gemm {
    /// The input; with `x_stride` its rows are `x_stride` apart (the first token of each row).
    pub x: Region,
    /// Row stride of `x` in elements, `None` for dense rows.
    pub x_stride: Option<usize>,
    /// The weight's layout name, `[outputs][inputs]`.
    pub w: String,
    /// The bias's layout name, `[outputs]`.
    pub b: Option<String>,
    /// The output.
    pub y: Region,
    /// Rows.
    pub rows: usize,
    /// Output columns.
    pub outputs: usize,
    /// Reduction length.
    pub inputs: usize,
}

/// One step of a pass.
#[derive(Debug, Clone, PartialEq)]
pub enum Op {
    /// `nembed_ln` of the pass's ids into `out`: word (+ token type) (+ position) rows, then
    /// the embedding layer norm (`emb.*` tensors).
    Embed {
        /// `[tokens][d]`.
        out: Region,
        /// Whether the family adds an absolute position row (not DeBERTa-v3).
        positions: bool,
        /// Zero padded rows after the norm (DeBERTa-v2 multiplies by the mask).
        mask_padded: bool,
        /// Position of a row's first token: 0, or RoBERTa's `pad_token_id + 1`.
        pos_offset: i32,
        /// The position padded tokens take (RoBERTa's `pad_token_id`), `None` to keep counting.
        pad_position: Option<i32>,
        /// Layer norm epsilon.
        eps: f32,
        /// Whether the family adds token type rows.
        token_types: bool,
    },
    /// An FP16 linear layer, the bias filled first and accumulated onto (`addmm`), optionally
    /// followed by ReLU (cuBLASLt's ReLU epilogue).
    Linear {
        /// The product.
        gemm: Gemm,
        /// ReLU of the output (DistilBERT's `pre_classifier`).
        relu: bool,
    },
    /// `nattn_flash_lens_h{64,32}`: each row attends to its first `len` keys.
    Attention {
        /// Fused `[tokens][3d]`.
        qkv: Region,
        /// `[tokens][d]`.
        out: Region,
        /// Model width.
        d: usize,
        /// Head width, 64 or 32.
        head_dim: usize,
        /// Score scale.
        scale: f32,
    },
    /// `nattn_flash_relbias_h64`: [`Op::Attention`] at heads of 64 with MPNet's relative
    /// position bias, the FP32 `[heads][32]` table `table`, added to each scaled score.
    RelBiasAttention {
        /// Fused `[tokens][3d]`.
        qkv: Region,
        /// `[tokens][d]`.
        out: Region,
        /// Model width.
        d: usize,
        /// Head width (the kernel takes 64; the host emulation any).
        head_dim: usize,
        /// Score scale, `1 / sqrt(head_dim)`.
        scale: f32,
        /// The bias table's layout name (`crate::layout::REL_BIAS`).
        table: String,
    },
    /// DeBERTa-v2's unfused disentangled attention (`ot_nn::kernels::deberta`) of the pass's
    /// rows `first..first + items`: their content, c2p and p2c scores against layer `layer`'s
    /// `pos_q` / `pos_k`, `nattn_deberta_rel`, `P · V` into the same rows of `out`. A pass is
    /// cut into such chunks so the scratch between the launches stays bounded.
    Disentangled {
        /// Fused `[tokens][3d]` of the whole pass.
        qkv: Region,
        /// `[tokens][d]` of the whole pass.
        out: Region,
        /// Model width.
        d: usize,
        /// Head width.
        head_dim: usize,
        /// The layer whose projections of the relative embeddings are used.
        layer: usize,
        /// The relative position settings.
        positions: RelPositions,
        /// First row of the chunk.
        first: usize,
        /// Rows in the chunk.
        items: usize,
    },
    /// `wenc_add_layernorm`: `x = x + dx`, then `dx = LN(x)`.
    AddLayerNorm {
        /// The residual, overwritten with the sum.
        x: Region,
        /// The branch, overwritten with the norm.
        dx: Region,
        /// Norm weight name.
        w: String,
        /// Norm bias name.
        b: String,
        /// Epsilon.
        eps: f32,
    },
    /// `wgelu_erf` in place.
    Gelu {
        /// FP16 values.
        x: Region,
    },
    /// `npool_cls_tanh` in place.
    Tanh {
        /// FP16 values.
        x: Region,
    },
    /// FP16 operands, FP32 output and an FP32 bias: the classifier's logits.
    LinearF32(Gemm),
    /// FP32 operands, output and bias: a sentence-transformers `Dense` layer before its
    /// activation.
    DenseF32(Gemm),
    /// `npool_mean`: the mean of each row's first `len` tokens, FP32 out; with `first_only`
    /// every length is 1, which is CLS pooling (the first token, widened to FP32).
    MeanPool {
        /// Pool the first token only.
        first_only: bool,
        /// `[tokens][d]`, FP16.
        x: Region,
        /// `[rows][d]`, FP32.
        out: Region,
        /// Tokens per row.
        seq: usize,
        /// Width.
        d: usize,
    },
    /// `npool_l2norm` of each FP32 row of `d` in place.
    L2Norm {
        /// The rows.
        x: Region,
        /// Width.
        d: usize,
    },
    /// An FP32 copy, device to device.
    Copy {
        /// Source.
        from: Region,
        /// Destination, the same length.
        to: Region,
    },
    /// `nhead_sigmoid` in place.
    Sigmoid {
        /// FP32 values.
        x: Region,
    },
    /// `nhead_softmax` of each row of `n` in place.
    Softmax {
        /// FP32 values.
        x: Region,
        /// Labels per row.
        n: usize,
    },
    /// No device work: in a stage run the executor reads `x` back under `stage`.
    Mark {
        /// The oracle's stage name (`emb`, `layer<k>`).
        stage: String,
        /// The FP16 activations it names.
        x: Region,
    },
}

/// What the host does with a sentence-transformers head after the device's part: the
/// activation of the `Dense` layer the device ran, the later `Dense` layers and `Normalize`.
/// No device kernel computes an FP32 `tanh`, so a model with `Dense` layers (DistilUSE) ends on
/// the host, on at most `rows × 512` values.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct HostTail {
    /// The activation of the last `Dense` layer the device ran.
    pub activation: Option<DenseActivation>,
    /// Index of the first `Dense` layer the host runs (with its weights from the model).
    pub first_host_layer: usize,
    /// `Normalize` on the host.
    pub normalize: bool,
}

/// What a pass leaves for the host to read.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Readback {
    /// A classifier or cross-encoder: `[class][labels]` logits and activated scores.
    Scores {
        /// Label names.
        labels: Vec<String>,
        /// FP32 logits.
        logits: Region,
        /// FP32 scores.
        scores: Region,
    },
    /// A backbone's hidden states: the FP16 `[class][bucket][d]` the last layer left, of which
    /// the host keeps the valid tokens.
    Tokens {
        /// The FP16 activations.
        x: Region,
        /// Model width.
        d: usize,
    },
    /// A sentence embedding: `[class][width]` FP32 values, then the host tail.
    Embeddings {
        /// The values.
        values: Region,
        /// Their width.
        width: usize,
        /// What the host still computes.
        tail: HostTail,
    },
}

/// One pass of one model at one [`PassKey`].
#[derive(Debug, Clone, PartialEq)]
pub struct Program {
    /// The pass shape.
    pub key: PassKey,
    /// The operations, in order.
    pub ops: Vec<Op>,
    /// What the host reads afterwards.
    pub readback: Readback,
}

/// Elements of each arena buffer a program needs, and its input sizes.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct ArenaSizes {
    /// The disentangled attention's scratch (`ot_nn` `DebertaScratch::needs`): elements of the
    /// scores (FP32) and probabilities (FP16), and of each of c2p and p2c (FP32); zero for a
    /// family without it.
    pub rel: [usize; 2],
    /// [`Self::rel`] of the FP32 mode, whose probabilities are FP32.
    pub rel32: [usize; 2],
    /// FP16 buffers, `Buf::HALF` order.
    pub half: [usize; 4],
    /// The same buffers in FP32, for a model in [`Precision::Fp32`].
    pub single: [usize; 4],
    /// FP32 buffers, `Buf::FLOAT` order.
    pub float: [usize; 2],
    /// Token ids (and token types) of a pass.
    pub tokens: usize,
    /// Rows of a pass (the lengths).
    pub rows: usize,
}

impl ArenaSizes {
    /// The elementwise maximum of two size sets.
    #[must_use]
    pub fn max(self, other: Self) -> Self {
        let pick = |a: usize, b: usize| a.max(b);
        Self {
            rel: std::array::from_fn(|i| pick(self.rel[i], other.rel[i])),
            rel32: std::array::from_fn(|i| pick(self.rel32[i], other.rel32[i])),
            half: std::array::from_fn(|i| pick(self.half[i], other.half[i])),
            single: std::array::from_fn(|i| pick(self.single[i], other.single[i])),
            float: std::array::from_fn(|i| pick(self.float[i], other.float[i])),
            tokens: pick(self.tokens, other.tokens),
            rows: pick(self.rows, other.rows),
        }
    }

    /// Whether every buffer of `self` holds `need`.
    #[must_use]
    pub(crate) fn holds(&self, need: &Self) -> bool {
        *self == self.max(*need)
    }

    /// Bytes of the arena: two per FP16 value, four per FP32 value, id and length, and the
    /// disentangled scratch (scores FP32 + probabilities FP16 or FP32, c2p + p2c FP32).
    #[must_use]
    pub fn bytes(&self) -> usize {
        2 * self.half.iter().sum::<usize>()
            + 4 * self.single.iter().sum::<usize>()
            + 4 * self.float.iter().sum::<usize>()
            + 8 * self.rel32[0]
            + 8 * self.rel32[1]
            + 4 * (2 * self.tokens + self.rows)
            + 6 * self.rel[0]
            + 8 * self.rel[1]
    }

    fn grow(&mut self, r: Region, precision: Precision) {
        let act = match precision {
            Precision::Fp16 => &mut self.half,
            Precision::Fp32 => &mut self.single,
        };
        let slot = match r.buf {
            Buf::X => &mut act[0],
            Buf::Dx => &mut act[1],
            Buf::Mid => &mut act[2],
            Buf::Wide => &mut act[3],
            Buf::F0 => &mut self.float[0],
            Buf::F1 => &mut self.float[1],
        };
        *slot = (*slot).max(r.len);
    }
}

impl Program {
    /// The arena this program needs at FP16.
    #[must_use]
    pub fn needs(&self) -> ArenaSizes {
        self.needs_at(Precision::Fp16)
    }

    /// The arena this program needs in `precision`.
    #[must_use]
    pub(crate) fn needs_at(&self, precision: Precision) -> ArenaSizes {
        let mut s = ArenaSizes {
            tokens: self.key.tokens(),
            rows: self.key.class,
            ..ArenaSizes::default()
        };
        for op in &self.ops {
            for r in op.regions() {
                s.grow(r, precision);
            }
            if let Op::Disentangled {
                d,
                head_dim,
                positions,
                items,
                ..
            } = op
            {
                let need = DebertaScratch::needs(DebertaAttention {
                    batch: *items,
                    seq: self.key.bucket,
                    d: *d,
                    head_dim: *head_dim,
                    positions: *positions,
                });
                let rel = match precision {
                    Precision::Fp16 => &mut s.rel,
                    Precision::Fp32 => &mut s.rel32,
                };
                *rel = std::array::from_fn(|i| rel[i].max(need[i]));
            }
        }
        match &self.readback {
            Readback::Scores { logits, scores, .. } => {
                s.grow(*logits, precision);
                s.grow(*scores, precision);
            }
            Readback::Embeddings { values, .. } => s.grow(*values, precision),
            Readback::Tokens { x, .. } => s.grow(*x, precision),
        }
        s
    }

    /// The weights the device keeps in FP32 (the classifier bias, `Dense` layers, MPNet's bias
    /// table); every other tensor is FP16.
    #[must_use]
    pub fn f32_weights(&self) -> Vec<String> {
        let mut out = Vec::new();
        for op in &self.ops {
            match op {
                Op::RelBiasAttention { table, .. } if !out.contains(table) => {
                    out.push(table.clone());
                }
                Op::LinearF32(g) => out.extend(g.b.iter().cloned()),
                Op::DenseF32(g) => {
                    out.push(g.w.clone());
                    out.extend(g.b.iter().cloned());
                }
                _ => {}
            }
        }
        out
    }
}

impl Op {
    /// Every region the operation touches.
    #[must_use]
    pub(crate) fn regions(&self) -> Vec<Region> {
        match self {
            Self::Embed { out, .. } => vec![*out],
            Self::Linear { gemm, .. } | Self::LinearF32(gemm) | Self::DenseF32(gemm) => {
                vec![gemm.x, gemm.y]
            }
            Self::Attention { qkv, out, .. }
            | Self::RelBiasAttention { qkv, out, .. }
            | Self::Disentangled { qkv, out, .. } => vec![*qkv, *out],
            Self::AddLayerNorm { x, dx, .. } => vec![*x, *dx],
            Self::Gelu { x }
            | Self::Tanh { x }
            | Self::L2Norm { x, .. }
            | Self::Sigmoid { x }
            | Self::Softmax { x, .. }
            | Self::Mark { x, .. } => vec![*x],
            Self::MeanPool { x, out, .. } => vec![*x, *out],
            Self::Copy { from, to } => vec![*from, *to],
        }
    }
}

/// The device inputs of one pass: ids and token types padded to `class × bucket`, a length per
/// row. Rows past the batch's are one pad token long; their outputs are dropped.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct PassInputs {
    /// `[class · bucket]` token ids.
    pub ids: Vec<i32>,
    /// `[class · bucket]` token types, when the family has them.
    pub type_ids: Option<Vec<i32>>,
    /// `[class]` valid lengths.
    pub lens: Vec<u32>,
}

impl PassInputs {
    /// Rows `rows` of `batch`, padded to `key`.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Shape`] when the rows do not fit the key or an id does not fit an `i32`.
    pub(crate) fn new(
        batch: &TokenBatch,
        rows: std::ops::Range<usize>,
        key: PassKey,
        pad: u32,
        with_types: bool,
    ) -> Result<Self, EncoderError> {
        let n = rows.len();
        let longest = batch
            .lengths()
            .get(rows.clone())
            .and_then(|l| l.iter().copied().max())
            .unwrap_or(usize::MAX);
        if n == 0 || n > key.class || longest > key.bucket {
            return Err(EncoderError::Shape(format!(
                "rows {rows:?} do not fit a pass of {} rows of {}",
                key.class, key.bucket
            )));
        }
        let to_i32 = |v: u32| {
            i32::try_from(v).map_err(|_| EncoderError::Shape(format!("id {v} exceeds i32")))
        };
        let pad = to_i32(pad)?;
        let mut ids = vec![pad; key.tokens()];
        let mut types = with_types.then(|| vec![0i32; key.tokens()]);
        let mut lens = vec![1u32; key.class];
        for (slot, r) in rows.enumerate() {
            let len = batch.lengths()[r];
            let row = &batch.row_ids(r)[..len];
            for (dst, &id) in ids[slot * key.bucket..].iter_mut().zip(row) {
                *dst = to_i32(id)?;
            }
            if let (Some(types), Some(src)) = (types.as_mut(), batch.row_types(r)) {
                for (dst, &t) in types[slot * key.bucket..].iter_mut().zip(&src[..len]) {
                    *dst = to_i32(t)?;
                }
            }
            lens[slot] =
                u32::try_from(len).map_err(|_| EncoderError::Shape(format!("row length {len}")))?;
        }
        Ok(Self {
            ids,
            type_ids: types,
            lens,
        })
    }
}

/// Runs programs: the CUDA device, or the host emulation of it.
pub(crate) trait Executor {
    /// Writes a pass's inputs where the next [`Executor::execute`] reads them.
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when an input does not fit the arena or a copy fails.
    fn upload(&mut self, inputs: &PassInputs) -> Result<(), EncoderError>;

    /// Runs `program`. With `stages`, every [`Op::Mark`] reads its region back under its name
    /// (an eager run, no graph).
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when an operation fails.
    fn execute(
        &mut self,
        program: &Program,
        stages: Option<&mut Stages>,
    ) -> Result<(), EncoderError>;

    /// Reads a region back, widening FP16 to `f32`.
    ///
    /// # Errors
    ///
    /// [`EncoderError`] when the copy fails.
    fn read(&mut self, region: Region) -> Result<Vec<f32>, EncoderError>;
}
