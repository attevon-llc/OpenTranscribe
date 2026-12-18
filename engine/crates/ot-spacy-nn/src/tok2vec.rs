//! spaCy's `Tok2Vec.v2` = `MultiHashEmbed.v2` >> `MaxoutWindowEncoder.v2`
//! (`spacy/ml/models/tok2vec.py`), as `en_core_web_sm` 3.8.0 configures it.
//!
//! * Embed: one `HashEmbed` per attribute column, concatenated, then
//!   `Maxout(nP=3) >> LayerNorm` (dropout is off at inference).
//! * Encode: `depth` residual blocks `expand_window(1) >> Maxout(nP=3) >> LayerNorm`, run
//!   through `with_array(pad=receptive_field)`: thinc's `ops.flatten(Xs, pad)` puts `pad` zero
//!   rows before, between and after the documents (`thinc/backends/ops.py`, `flatten`), and the
//!   padding rows go through every block too. With one document per call the output equals
//!   spaCy's for any batch: `pad` = depth × window, so no row of a document can see another.

use ndarray::{Array2, Axis, concatenate, s};

use crate::layers::hashembed::HashEmbed;
use crate::layers::layernorm::LayerNorm;
use crate::layers::maxout::Maxout;
use crate::layers::window::seq2col;
use crate::thinc_bytes::{Node, ThincModel};
use crate::{Attr, Error, Result, TokenFeatures};

/// One `Maxout >> LayerNorm` pair.
#[derive(Clone, Debug)]
struct MaxoutNorm {
    maxout: Maxout,
    norm: LayerNorm,
}

impl MaxoutNorm {
    fn forward(&self, x: ndarray::ArrayView2<'_, f32>) -> Array2<f32> {
        self.norm.forward(self.maxout.forward(x).view())
    }
}

/// The intermediate outputs of one document, for the per-layer parity test.
#[derive(Clone, Debug)]
pub struct Tok2VecLayers {
    /// The embed output (`MultiHashEmbed`).
    pub embed: Array2<f32>,
    /// The output after each residual block; the last is the layer's output.
    pub blocks: Vec<Array2<f32>>,
}

/// A whole `Tok2Vec` chain.
#[derive(Clone, Debug)]
pub struct Tok2Vec {
    columns: Vec<Attr>,
    embeds: Vec<HashEmbed>,
    mix: MaxoutNorm,
    blocks: Vec<MaxoutNorm>,
    window: usize,
    pad: usize,
}

impl Tok2Vec {
    /// Finds the one `Tok2Vec` chain inside a component's model tree.
    ///
    /// # Errors
    /// [`Error::Structure`] when the tree holds no chain of the supported shape, or more than one.
    pub(crate) fn from_model(model: &ThincModel) -> Result<Self> {
        let columns = columns(model)?;
        let embeds = model
            .named("hashembed")
            .map(HashEmbed::from_node)
            .collect::<Result<Vec<_>>>()?;
        if embeds.len() != columns.len() || embeds.iter().enumerate().any(|(i, e)| e.column() != i)
        {
            return Err(Error::Structure(
                "hashembed tables do not cover the extracted columns in order".into(),
            ));
        }
        let concat: usize = embeds.iter().map(HashEmbed::width).sum();
        let maxouts: Vec<&Node> = model.named("maxout").collect();
        let norms: Vec<&Node> = model.named("layernorm").collect();
        if maxouts.len() != norms.len() || maxouts.len() < 2 {
            return Err(Error::Structure(
                "maxout and layernorm layers do not pair".into(),
            ));
        }
        let mut pairs = maxouts
            .iter()
            .zip(&norms)
            .map(|(m, n)| {
                Ok(MaxoutNorm {
                    maxout: Maxout::from_node(m)?,
                    norm: LayerNorm::from_node(n)?,
                })
            })
            .collect::<Result<Vec<_>>>()?;
        let mix = pairs.remove(0);
        if mix.maxout.n_in() != concat {
            return Err(Error::Structure(format!(
                "embed maxout reads {} columns, the tables give {concat}",
                mix.maxout.n_in()
            )));
        }
        let window = single_int(model, "expand_window", "window_size")?;
        let width = mix.maxout.n_out();
        if pairs
            .iter()
            .any(|p| p.maxout.n_in() != width * (2 * window + 1) || p.maxout.n_out() != width)
        {
            return Err(Error::Structure("encoder block widths do not chain".into()));
        }
        let pad = model
            .nodes
            .iter()
            .filter(|n| n.name.starts_with("with_array(residual("))
            .map(|n| n.int_attr("pad"))
            .collect::<Result<Vec<_>>>()?;
        let [pad] = pad.as_slice() else {
            return Err(Error::Structure("expected one padded encoder".into()));
        };
        let pad = usize::try_from(*pad).map_err(|_| Error::Structure("negative pad".into()))?;
        Ok(Self {
            columns,
            embeds,
            mix,
            blocks: pairs,
            window,
            pad,
        })
    }

    /// Output width.
    #[must_use]
    pub(crate) fn width(&self) -> usize {
        self.mix.maxout.n_out()
    }

    /// The token vectors of one document.
    #[must_use]
    pub fn forward(&self, tokens: &[TokenFeatures]) -> Array2<f32> {
        let mut layers = self.forward_layers(tokens);
        layers.blocks.pop().unwrap_or(layers.embed)
    }

    /// The token vectors of one document with every intermediate output.
    #[must_use]
    pub fn forward_layers(&self, tokens: &[TokenFeatures]) -> Tok2VecLayers {
        let embed = self.embed(tokens);
        let n = tokens.len();
        let mut flat = Array2::<f32>::zeros((n + 2 * self.pad, self.width()));
        flat.slice_mut(s![self.pad..self.pad + n, ..])
            .assign(&embed);
        let mut blocks = Vec::with_capacity(self.blocks.len());
        for block in &self.blocks {
            let y = block.forward(seq2col(flat.view(), self.window).view());
            flat += &y;
            blocks.push(flat.slice(s![self.pad..self.pad + n, ..]).to_owned());
        }
        Tok2VecLayers { embed, blocks }
    }

    fn embed(&self, tokens: &[TokenFeatures]) -> Array2<f32> {
        let parts: Vec<Array2<f32>> = self
            .embeds
            .iter()
            .zip(&self.columns)
            .map(|(table, attr)| {
                let ids: Vec<u64> = tokens.iter().map(|t| attr.of(t)).collect();
                table.forward(&ids)
            })
            .collect();
        let views: Vec<_> = parts.iter().map(|p| p.view()).collect();
        let concat = concatenate(Axis(1), &views).unwrap_or_else(|_| Array2::zeros((0, 0)));
        self.mix.forward(concat.view())
    }
}

fn columns(model: &ThincModel) -> Result<Vec<Attr>> {
    let nodes: Vec<&Node> = model.named("extract_features").collect();
    let [node] = nodes.as_slice() else {
        return Err(Error::Structure(
            "expected one extract_features layer".into(),
        ));
    };
    node.attrs
        .get("columns")
        .and_then(rmpv::Value::as_array)
        .ok_or_else(|| Error::Structure("extract_features without columns".into()))?
        .iter()
        .map(|v| {
            v.as_str()
                .ok_or_else(|| Error::Structure("column name is not a string".into()))
                .and_then(Attr::from_name)
        })
        .collect()
}

fn single_int(model: &ThincModel, node: &str, attr: &str) -> Result<usize> {
    let values = model
        .named(node)
        .map(|n| n.int_attr(attr))
        .collect::<Result<Vec<_>>>()?;
    let first = values
        .first()
        .ok_or_else(|| Error::Structure(format!("no {node} layer")))?;
    if values.iter().any(|v| v != first) {
        return Err(Error::Structure(format!(
            "{node} layers disagree on {attr}"
        )));
    }
    usize::try_from(*first).map_err(|_| Error::Structure(format!("negative {attr}")))
}
