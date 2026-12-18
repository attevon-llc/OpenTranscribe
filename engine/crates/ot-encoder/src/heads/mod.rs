//! Host references of the heads (`src/heads/`).
//!
//! - [`classify`]: sequence classification and the cross-encoder logit.
//! - [`pool`]: sentence-transformers pooling, `Dense` and `Normalize`.
//! - [`device`]: the same heads as device operations, and the host tail they leave.
//!
//! They take the encoder's last hidden state `[rows][seq][d]` and the batch's lengths, so every
//! backend that produces a hidden state on the host can reuse them; the device path runs its own
//! kernels (`npool_*`, `nhead_*`) and is judged against these.

pub mod classify;
pub mod device;
pub mod pool;

use crate::backend::Output;
use crate::batch::TokenBatch;
use crate::head::Head;
use crate::layout;
use crate::manifest::Manifest;
use crate::reference::bert::Linear;
use crate::weights::{TensorSource, WeightsError};

/// A head's weights in `f32` host memory.
#[derive(Debug, Clone)]
pub(crate) enum HeadWeights {
    /// Pooling dense layer and classifier.
    Classify {
        /// `head.pool.w`, `head.pool.b`.
        pool: Linear,
        /// `head.cls.w`, `head.cls.b`.
        cls: Linear,
    },
    /// A CTC head's `lm_head`: `head.cls.w` `[vocab, d]`, `head.cls.b`.
    Ctc {
        /// The per-frame linear layer.
        lm_head: Linear,
    },
    /// No head weights here: a backbone's hidden states ([`Head::Tokens`], and the encoder
    /// output of [`Head::Span`], whose weights [`crate::span`] reads).
    None,
    /// sentence-transformers `Dense` layers: weight and optional bias.
    Embed {
        /// One entry per layer, in order.
        dense: Vec<(Vec<f32>, Option<Vec<f32>>)>,
    },
}

impl HeadWeights {
    /// Reads the head's tensors from `src`.
    ///
    /// # Errors
    ///
    /// [`WeightsError`] for a tensor that cannot be read.
    pub(crate) fn new(src: &dyn TensorSource, head: &Head) -> Result<Self, WeightsError> {
        let get = |name: &str| src.tensor_f32(name);
        Ok(match head {
            Head::Tokens | Head::Span { .. } => Self::None,
            Head::Classify { .. } | Head::MeanClassify { .. } => Self::Classify {
                pool: (get(layout::HEAD_POOL_W)?, get(layout::HEAD_POOL_B)?),
                cls: (get(layout::HEAD_CLS_W)?, get(layout::HEAD_CLS_B)?),
            },
            Head::Ctc { .. } => Self::Ctc {
                lm_head: (get(layout::HEAD_CLS_W)?, get(layout::HEAD_CLS_B)?),
            },
            Head::Embed { dense, .. } => Self::Embed {
                dense: dense
                    .iter()
                    .enumerate()
                    .map(|(k, l)| {
                        let bias = if l.bias {
                            Some(get(&layout::dense_b(k))?)
                        } else {
                            None
                        };
                        Ok((get(&layout::dense_w(k))?, bias))
                    })
                    .collect::<Result<_, WeightsError>>()?,
            },
        })
    }
}

/// The head of `manifest` over a hidden state, with its weights.
#[must_use]
pub(crate) fn apply(
    manifest: &Manifest,
    weights: &HeadWeights,
    hidden: &[f32],
    batch: &TokenBatch,
) -> Output {
    let d = manifest.dims.hidden_size;
    match (&manifest.head, weights) {
        (
            Head::Classify {
                pooler,
                labels,
                activation,
            },
            HeadWeights::Classify { pool, cls },
        ) => {
            let first = classify::first_tokens(hidden, batch.rows(), batch.seq(), d);
            let logits = classify::logits(&first, d, pool, *pooler, cls);
            let scores = classify::activate(&logits, labels.len(), *activation);
            Output::Scores {
                labels: labels.clone(),
                logits,
                scores,
            }
        }
        (
            Head::Embed {
                pooling,
                dense,
                normalize,
            },
            HeadWeights::Embed { dense: weights },
        ) => {
            let mut x = pool::pool(hidden, batch.lengths(), batch.seq(), d, *pooling);
            for (layer, (w, b)) in dense.iter().zip(weights) {
                x = pool::dense(&x, layer, w, b.as_deref());
            }
            if *normalize {
                pool::normalize(&mut x, manifest.head.output_width(d));
            }
            Output::Embeddings {
                dim: manifest.head.output_width(d),
                values: x,
            }
        }
        (Head::Tokens | Head::Span { .. }, HeadWeights::None) => Output::Tokens {
            dim: d,
            values: crate::runner::valid_tokens(hidden, batch.seq(), batch.lengths(), d),
        },
        // `HeadWeights::new` builds the weights from the same head, so the pair always matches;
        // an empty output is the defensive answer rather than a panic on a request path.
        _ => Output::Embeddings {
            dim: 0,
            values: Vec::new(),
        },
    }
}
