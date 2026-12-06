//! spaCy's `TransitionBasedParser.v2` model (`spacy/ml/models/parser.py`,
//! `spacy/ml/tb_framework.py`) as the greedy C loop evaluates it (`spacy/ml/parser_model.pyx`,
//! `predict_states` and `sum_state_features`, lines 100-178):
//!
//! 1. token vectors: tok2vec output through a `Linear` to the hidden width;
//! 2. `PrecomputableAffine` (`spacy/ml/_precomputable_affine.py`): every token's contribution
//!    for each of the `nF` feature slots, `(N + 1, nF, nO, nP)` with row 0 the learned padding;
//! 3. per step: start from zero, add the `nF` slices of the state's context tokens in slot
//!    order (`saxpy` with alpha 1), add the bias, take the max of the `nP` pieces;
//! 4. the upper `Linear` to one score per move (no class is marked unseen in a loaded model).

use ndarray::{Array1, Array2, ArrayView2};

use crate::layers::gemm::matmul_nt;
use crate::layers::linear::Linear;
use crate::layers::maxout::max_first;
use crate::thinc_bytes::{Node, ThincModel};
use crate::tok2vec::Tok2Vec;
use crate::{Error, Result};

/// The parser or NER model.
#[derive(Clone, Debug)]
pub struct ParserModel {
    tok2vec: Option<Tok2Vec>,
    linear: Linear,
    lower_w: Array2<f32>,
    lower_b: Array1<f32>,
    lower_pad: Array1<f32>,
    upper: Linear,
    n_f: usize,
    n_o: usize,
    n_p: usize,
}

/// The precomputed feature contributions of one document.
#[derive(Clone, Debug)]
pub struct Precomputed {
    /// `(N, nF * nO * nP)`: token `t`'s contribution in every slot.
    cached: Array2<f32>,
}

impl ParserModel {
    /// Builds the model from a component's `model` bytes. The parser's tok2vec is a listener of
    /// the shared one (none here); the NER carries its own, which is read too.
    ///
    /// # Errors
    /// [`Error::Structure`] when the tree is not a `TransitionBasedParser.v2` with an upper layer.
    pub fn from_bytes(bytes: &[u8]) -> Result<Self> {
        let model = ThincModel::from_bytes(bytes)?;
        let root = model
            .nodes
            .first()
            .filter(|n| n.name == "parser_model")
            .ok_or_else(|| Error::Structure("root is not parser_model".into()))?;
        let reference = |name: &str| -> Result<&Node> {
            root.refs
                .get(name)
                .copied()
                .flatten()
                .and_then(|i| model.nodes.get(i))
                .ok_or_else(|| Error::Structure(format!("parser_model has no {name}")))
        };
        let lower = reference("lower")?;
        let upper = Linear::from_node(reference("upper")?)?;
        let linears: Vec<&Node> = model.named("linear").collect();
        // Walk order: the upper layer first, then the tok2vec chain's Linear.
        let [_, linear] = linears.as_slice() else {
            return Err(Error::Structure("expected two linear layers".into()));
        };
        let linear = Linear::from_node(linear)?;
        let (n_f, n_o, n_p, n_i) = (
            lower.dim("nF")?,
            lower.dim("nO")?,
            lower.dim("nP")?,
            lower.dim("nI")?,
        );
        let w = lower.param("W", &[n_f, n_o, n_p, n_i])?;
        let b = lower.param("b", &[n_o, n_p])?;
        let pad = lower.param("pad", &[1, n_f, n_o, n_p])?;
        if linear.n_out() != n_i || upper.n_in() != n_o {
            return Err(Error::Structure("parser layer widths do not chain".into()));
        }
        let tok2vec = if model.named("extract_features").next().is_some() {
            Some(Tok2Vec::from_model(&model)?)
        } else {
            None
        };
        Ok(Self {
            tok2vec,
            linear,
            lower_w: Array2::from_shape_vec((n_f * n_o * n_p, n_i), w.data.clone())
                .map_err(|e| Error::Structure(e.to_string()))?,
            lower_b: Array1::from_vec(b.data.clone()),
            lower_pad: Array1::from_vec(pad.data.clone()),
            upper,
            n_f,
            n_o,
            n_p,
        })
    }

    /// The model's own tok2vec (the NER's), if it has one.
    #[must_use]
    pub fn tok2vec(&self) -> Option<&Tok2Vec> {
        self.tok2vec.as_ref()
    }

    /// Feature slots per state.
    #[must_use]
    pub fn n_features(&self) -> usize {
        self.n_f
    }

    /// Number of move classes scored.
    #[must_use]
    pub fn n_classes(&self) -> usize {
        self.upper.n_out()
    }

    /// Step 1: the tok2vec output through the `Linear` (`tok2vec >> list2array >> linear`).
    #[must_use]
    pub fn token_vectors(&self, tok2vec_out: ArrayView2<'_, f32>) -> Array2<f32> {
        self.linear.forward(tok2vec_out)
    }

    /// Step 2: every token's contribution for every feature slot.
    #[must_use]
    pub fn precompute(&self, token_vectors: ArrayView2<'_, f32>) -> Precomputed {
        Precomputed {
            cached: matmul_nt(token_vectors, self.lower_w.view()),
        }
    }

    /// Steps 3 and 4: the move scores of one state given its context tokens (-1 = padding).
    #[must_use]
    pub fn scores(&self, pre: &Precomputed, context: &[i32]) -> Vec<f32> {
        let width = self.n_o * self.n_p;
        let mut unmaxed = vec![0.0_f32; width];
        for (slot, &token) in context.iter().enumerate().take(self.n_f) {
            let range = slot * width..(slot + 1) * width;
            let feature = usize::try_from(token)
                .ok()
                .and_then(|t| {
                    pre.cached
                        .row(t)
                        .as_slice()
                        .map(|r| r[range.clone()].to_vec())
                })
                .unwrap_or_else(|| self.lower_pad.slice(ndarray::s![range]).to_vec());
            for (acc, v) in unmaxed.iter_mut().zip(&feature) {
                *acc += v;
            }
        }
        for (acc, b) in unmaxed.iter_mut().zip(&self.lower_b) {
            *acc += b;
        }
        let hidden: Vec<f32> = unmaxed
            .chunks_exact(self.n_p)
            .map(|pieces| max_first(pieces.iter().copied()))
            .collect();
        let hidden = Array2::from_shape_vec((1, self.n_o), hidden)
            .unwrap_or_else(|_| Array2::zeros((1, self.n_o)));
        self.upper
            .forward(hidden.view())
            .into_raw_vec_and_offset()
            .0
    }
}
