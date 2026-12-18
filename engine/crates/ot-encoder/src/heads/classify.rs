//! Sequence classification and the cross-encoder logit.
//!
//! `BertForSequenceClassification`: `classifier(tanh(pooler.dense(h[:, 0])))`;
//! `XLMRobertaClassificationHead`: `out_proj(tanh(dense(h[:, 0])))`, the same arithmetic under
//! other names; `DistilBertForSequenceClassification`: `classifier(relu(pre_classifier(h[:, 0])))`.
//! The first position is taken whatever the padding, as all three do.

use ot_nn::reference::head::sigmoid_one as sigmoid;

use crate::head::{Activation, PoolerActivation};
use crate::reference::bert::Linear;
use crate::reference::ops::{linear, softmax_inplace, tanh};

/// Row 0 of every sequence: `[rows][d]` out of `[rows][seq][d]`.
#[must_use]
pub(crate) fn first_tokens(hidden: &[f32], rows: usize, seq: usize, d: usize) -> Vec<f32> {
    (0..rows)
        .flat_map(|r| hidden[r * seq * d..r * seq * d + d].iter().copied())
        .collect()
}

/// The logits `[rows][labels]` from the first tokens `[rows][d]`.
#[must_use]
pub(crate) fn logits(
    first: &[f32],
    d: usize,
    pool: &Linear,
    act: PoolerActivation,
    cls: &Linear,
) -> Vec<f32> {
    let mut pooled = linear(first, d, &pool.0, Some(&pool.1));
    for v in &mut pooled {
        *v = match act {
            PoolerActivation::Tanh => tanh(*v),
            PoolerActivation::Relu => v.max(0.0),
        };
    }
    linear(&pooled, d, &cls.0, Some(&cls.1))
}

/// The activation of the logits, per row of `labels`.
#[must_use]
pub(crate) fn activate(logits: &[f32], labels: usize, activation: Activation) -> Vec<f32> {
    let mut out = logits.to_vec();
    match activation {
        Activation::Identity => {}
        Activation::Sigmoid => out.iter_mut().for_each(|v| *v = sigmoid(*v)),
        Activation::Softmax => out
            .chunks_exact_mut(labels.max(1))
            .for_each(softmax_inplace),
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn softmax_is_per_row_and_sigmoid_per_label() {
        let soft = activate(&[0.0, 0.0, 1.0, 1.0], 2, Activation::Softmax);
        assert_eq!(soft, vec![0.5, 0.5, 0.5, 0.5]);
        let sig = activate(&[0.0, 0.0], 2, Activation::Sigmoid);
        assert_eq!(sig, vec![0.5, 0.5]);
    }

    #[test]
    fn distilbert_relu_clips_the_pooled_vector() {
        let pool = (vec![1.0, 0.0, 0.0, 1.0], vec![0.0, 0.0]);
        let cls = (vec![1.0, 1.0], vec![0.0]);
        let relu = logits(&[-2.0, 3.0], 2, &pool, PoolerActivation::Relu, &cls);
        assert_eq!(relu, vec![3.0]);
    }
}
