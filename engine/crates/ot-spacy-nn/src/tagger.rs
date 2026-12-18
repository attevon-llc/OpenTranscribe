//! spaCy's `Tagger.v2` over the shared tok2vec (`spacy/pipeline/tagger.pyx`): a softmax layer
//! whose logits (`normalize=false` at inference) are reduced with numpy's `argmax`, which picks
//! the first of equal maxima (`Tagger.predict`).

use ndarray::{Array2, ArrayView2};

use crate::layers::linear::Linear;
use crate::thinc_bytes::ThincModel;
use crate::{Error, Result};

/// The tagger: label names and its output layer.
#[derive(Clone, Debug)]
pub struct Tagger {
    labels: Vec<String>,
    softmax: Linear,
}

impl Tagger {
    /// Builds the tagger from its `model` bytes and its `cfg` JSON (which lists the labels).
    ///
    /// # Errors
    /// [`Error::Structure`] or [`Error::Config`] when the files do not fit.
    pub(crate) fn from_files(model: &[u8], cfg: &[u8]) -> Result<Self> {
        let cfg: serde_json::Value =
            serde_json::from_slice(cfg).map_err(|e| Error::Config(format!("tagger cfg: {e}")))?;
        let labels = cfg
            .get("labels")
            .and_then(serde_json::Value::as_array)
            .ok_or_else(|| Error::Config("tagger cfg has no labels".into()))?
            .iter()
            .map(|v| v.as_str().map(str::to_owned))
            .collect::<Option<Vec<_>>>()
            .ok_or_else(|| Error::Config("tagger label is not a string".into()))?;
        let model = ThincModel::from_bytes(model)?;
        let nodes: Vec<_> = model.named("softmax").collect();
        let [node] = nodes.as_slice() else {
            return Err(Error::Structure("expected one softmax layer".into()));
        };
        let softmax = Linear::from_node(node)?;
        if softmax.n_out() != labels.len() {
            return Err(Error::Structure(format!(
                "softmax has {} outputs for {} labels",
                softmax.n_out(),
                labels.len()
            )));
        }
        Ok(Self { labels, softmax })
    }

    /// Tag names, in class order.
    #[must_use]
    pub(crate) fn labels(&self) -> &[String] {
        &self.labels
    }

    /// The logits of every token.
    #[must_use]
    pub fn scores(&self, tokvecs: ArrayView2<'_, f32>) -> Array2<f32> {
        self.softmax.forward(tokvecs)
    }

    /// The tag class of every token.
    #[must_use]
    pub(crate) fn predict(&self, tokvecs: ArrayView2<'_, f32>) -> Vec<usize> {
        self.scores(tokvecs)
            .rows()
            .into_iter()
            .map(|row| argmax_first(row.iter().copied()))
            .collect()
    }
}

/// numpy's `argmax`: the index of the first maximum.
pub(crate) fn argmax_first(values: impl Iterator<Item = f32>) -> usize {
    let mut best = 0;
    let mut best_value = f32::NEG_INFINITY;
    for (i, v) in values.enumerate() {
        if i == 0 || v > best_value {
            best = i;
            best_value = v;
        }
    }
    best
}
