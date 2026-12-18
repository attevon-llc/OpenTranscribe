//! The heads on the device: the operations after the encoder and what the host reads back.
//!
//! - **Classifier / cross-encoder** (`BertForSequenceClassification`,
//!   `XLMRobertaClassificationHead`, DistilBERT's `pre_classifier`): the first token of every
//!   row is read in place by a strided product (`x_stride = bucket · d`, cudakit `with_strides`)
//!   through the pooling dense layer into `Mid`, then `npool_cls_tanh` (or the product's ReLU
//!   epilogue for DistilBERT); the classifier is an FP16 product with FP32 output and an FP32
//!   bias into `F0` (the logits); `F1` gets a copy activated in place by `nhead_sigmoid` or
//!   `nhead_softmax` as the manifest says (`Identity`: the copy is the raw logit, the
//!   cross-encoder's score).
//! - **Sentence embedding**: `npool_mean` into `F0` (CLS pooling is the same kernel over a
//!   length of 1 per row, the first token); then `npool_l2norm` when `Normalize` follows
//!   directly; a `Dense` layer (DistilUSE) runs as an FP32 product into `F1` and the host applies
//!   its `tanh`, any later layer and `Normalize` ([`HostTail`]) with [`super::pool`]'s functions,
//!   because no kernel computes an FP32 `tanh`.
//!
//! - **Backbone hidden states** ([`Head::Tokens`], and the encoder of [`Head::Span`]): no
//!   operation; the host reads the last layer's FP16 `X` back and keeps the valid tokens. The
//!   span model (`crate::device::span`) instead runs its head on `X` where it lies.
//!
//! `finish` turns the values read back into the backend's [`Output`], rows in batch order.

use ot_nn::kernels::head::MAX_LOGITS;

use super::pool;
use crate::backend::Output;
use crate::graph::PassKey;
use crate::head::{Activation, DenseActivation, DenseLayer, Head, PoolerActivation, Pooling};
use crate::layout;
use crate::manifest::Manifest;
use crate::program::{Buf, Gemm, HostTail, Op, Readback, Region};

/// The wav2vec2 heads are not token programs: `families::wav2vec2::DeviceWav2vec2` runs them.
const AUDIO_HEAD: &str = "a wav2vec2 head (families::wav2vec2 runs it, not a token program)";

/// Why the head of `manifest` cannot run on the device, if it cannot.
///
/// # Errors
///
/// A message naming the limit: more than [`MAX_LOGITS`] labels under a softmax, or max pooling
/// (no app model uses it; the host reference runs it).
pub(crate) fn support(manifest: &Manifest) -> Result<(), String> {
    match &manifest.head {
        Head::Classify {
            labels, activation, ..
        } => {
            if *activation == Activation::Softmax && labels.len() > MAX_LOGITS {
                return Err(format!(
                    "a softmax over {} labels (the kernel takes {MAX_LOGITS})",
                    labels.len()
                ));
            }
            Ok(())
        }
        Head::Embed { pooling, .. } if *pooling == Pooling::Max => Err(format!(
            "{pooling:?} pooling on the device (no kernel; no app model uses it)"
        )),
        Head::Embed { .. } | Head::Tokens | Head::Span { .. } => Ok(()),
        Head::MeanClassify { .. } | Head::Ctc { .. } => Err(AUDIO_HEAD.into()),
    }
}

/// Appends the head's operations for `key` to `ops` and returns what to read back.
///
/// # Errors
///
/// [`support`]'s message.
pub(crate) fn ops(
    manifest: &Manifest,
    key: PassKey,
    ops: &mut Vec<Op>,
) -> Result<Readback, String> {
    support(manifest)?;
    let d = manifest.dims.hidden_size;
    Ok(match &manifest.head {
        Head::Classify {
            pooler,
            labels,
            activation,
        } => classify(ops, key, d, (*pooler, labels, *activation)),
        Head::Embed {
            pooling,
            dense,
            normalize,
        } => embed(ops, key, d, (*pooling, dense, *normalize)),
        // The span head reads the backbone's X in place (`device::span`).
        Head::Tokens | Head::Span { .. } => Readback::Tokens {
            x: Region::new(Buf::X, key.tokens() * d),
            d,
        },
        Head::MeanClassify { .. } | Head::Ctc { .. } => return Err(AUDIO_HEAD.into()),
    })
}

/// The classifier's operations: pooler on the first tokens, logits, activated copy.
fn classify(
    ops: &mut Vec<Op>,
    key: PassKey,
    d: usize,
    (pooler, labels, activation): (PoolerActivation, &[String], Activation),
) -> Readback {
    let rows = key.class;
    let pooled = Region::new(Buf::Mid, rows * d);
    ops.push(Op::Linear {
        gemm: Gemm {
            // The first token of each row: rows `bucket · d` apart, the last one ending `d`
            // after its start.
            x: Region::new(Buf::X, (rows - 1) * key.bucket * d + d),
            x_stride: Some(key.bucket * d),
            w: layout::HEAD_POOL_W.into(),
            b: Some(layout::HEAD_POOL_B.into()),
            y: pooled,
            rows,
            outputs: d,
            inputs: d,
        },
        relu: pooler == PoolerActivation::Relu,
    });
    if pooler == PoolerActivation::Tanh {
        ops.push(Op::Tanh { x: pooled });
    }
    let n = labels.len();
    let (logits, scores) = (
        Region::new(Buf::F0, rows * n),
        Region::new(Buf::F1, rows * n),
    );
    ops.push(Op::LinearF32(Gemm {
        x: pooled,
        x_stride: None,
        w: layout::HEAD_CLS_W.into(),
        b: Some(layout::HEAD_CLS_B.into()),
        y: logits,
        rows,
        outputs: n,
        inputs: d,
    }));
    ops.push(Op::Copy {
        from: logits,
        to: scores,
    });
    match activation {
        Activation::Sigmoid => ops.push(Op::Sigmoid { x: scores }),
        Activation::Softmax => ops.push(Op::Softmax { x: scores, n }),
        Activation::Identity => {}
    }
    Readback::Scores {
        labels: labels.to_vec(),
        logits,
        scores,
    }
}

/// The sentence-embedding operations: pooling, then `Normalize` or the first `Dense` layer.
fn embed(
    ops: &mut Vec<Op>,
    key: PassKey,
    d: usize,
    (pooling, dense, normalize): (Pooling, &[DenseLayer], bool),
) -> Readback {
    let rows = key.class;
    let pooled = Region::new(Buf::F0, rows * d);
    ops.push(Op::MeanPool {
        first_only: pooling == Pooling::Cls,
        x: Region::new(Buf::X, key.tokens() * d),
        out: pooled,
        seq: key.bucket,
        d,
    });
    let Some(first) = dense.first() else {
        if normalize {
            ops.push(Op::L2Norm { x: pooled, d });
        }
        return Readback::Embeddings {
            values: pooled,
            width: d,
            tail: HostTail::default(),
        };
    };
    let out = Region::new(Buf::F1, rows * first.out_features);
    ops.push(Op::DenseF32(Gemm {
        x: pooled,
        x_stride: None,
        w: layout::dense_w(0),
        b: first.bias.then(|| layout::dense_b(0)),
        y: out,
        rows,
        outputs: first.out_features,
        inputs: first.in_features,
    }));
    Readback::Embeddings {
        values: out,
        width: first.out_features,
        tail: HostTail {
            activation: Some(first.activation),
            first_host_layer: 1,
            normalize,
        },
    }
}

/// `Dense` layers the host runs: weight and optional bias, in order from
/// [`HostTail::first_host_layer`].
pub(crate) type TailWeights = [DenseWeights];

/// One `Dense` layer's FP32 weight and optional bias.
pub(crate) type DenseWeights = (Vec<f32>, Option<Vec<f32>>);

/// The pass's rows that carry batch rows: their lengths, and the pass's row length.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Used<'a> {
    /// Lengths of the batch rows the pass carries, in order.
    pub lengths: &'a [usize],
    /// Tokens per pass row.
    pub bucket: usize,
}

/// The used rows of a pass's read-back values as an [`Output`], after the host tail.
#[must_use]
pub(crate) fn finish(
    manifest: &Manifest,
    readback: &Readback,
    values: (Vec<f32>, Option<Vec<f32>>),
    used: Used<'_>,
    tail_weights: &TailWeights,
) -> Output {
    let Used { lengths, bucket } = used;
    let used = lengths.len();
    match readback {
        Readback::Tokens { d, .. } => Output::Tokens {
            dim: *d,
            values: crate::runner::valid_tokens(&values.0, bucket, lengths, *d),
        },
        Readback::Scores { labels, .. } => {
            let n = labels.len();
            let (mut logits, scores) = values;
            logits.truncate(used * n);
            let mut scores = scores.unwrap_or_else(|| logits.clone());
            scores.truncate(used * n);
            Output::Scores {
                labels: labels.clone(),
                logits,
                scores,
            }
        }
        Readback::Embeddings { width, tail, .. } => {
            let (mut x, _) = values;
            x.truncate(used * width);
            if tail.activation == Some(DenseActivation::Tanh) {
                x.iter_mut()
                    .for_each(|v| *v = crate::reference::ops::tanh(*v));
            }
            let mut width = *width;
            if let Head::Embed { dense, .. } = &manifest.head {
                for (layer, (w, b)) in dense.iter().skip(tail.first_host_layer).zip(tail_weights) {
                    x = pool::dense(&x, layer, w, b.as_deref());
                    width = layer.out_features;
                }
            }
            if tail.normalize {
                pool::normalize(&mut x, width);
            }
            Output::Embeddings {
                dim: width,
                values: x,
            }
        }
    }
}

/// Concatenates per-pass outputs in order.
#[must_use]
pub(crate) fn concat(parts: Vec<Output>) -> Option<Output> {
    let mut parts = parts.into_iter();
    let mut out = parts.next()?;
    for part in parts {
        match (&mut out, part) {
            (
                Output::Scores { logits, scores, .. },
                Output::Scores {
                    logits: l,
                    scores: s,
                    ..
                },
            ) => {
                logits.extend(l);
                scores.extend(s);
            }
            (Output::Embeddings { values, .. }, Output::Embeddings { values: v, .. })
            | (Output::Tokens { values, .. }, Output::Tokens { values: v, .. }) => {
                values.extend(v);
            }
            _ => return None,
        }
    }
    Some(out)
}

/// The host tail's `Dense` weights from `src`: every layer after the first, which the device
/// runs ([`HostTail::first_host_layer`] is 1).
///
/// # Errors
///
/// [`crate::weights::WeightsError`] for a tensor that cannot be read.
pub(crate) fn tail_weights(
    src: &dyn crate::weights::TensorSource,
) -> Result<Vec<DenseWeights>, crate::weights::WeightsError> {
    let Head::Embed { dense, .. } = &src.manifest().head else {
        return Ok(Vec::new());
    };
    dense
        .iter()
        .enumerate()
        .skip(1)
        .map(|(k, layer)| {
            let bias = if layer.bias {
                Some(src.tensor_f32(&layout::dense_b(k))?)
            } else {
                None
            };
            Ok((src.tensor_f32(&layout::dense_w(k))?, bias))
        })
        .collect()
}
