//! Names and shapes of the tensors in an exported `weights.safetensors`
//!
//! The export fuses what the device path reads together, as mimizuku's loader does
//! (`src/model.rs` at `0a0aced`): q, k and v of each self-attention into one `[3d, d]` weight
//! with a zero k bias (Whisper's k projections have none), and every decoder layer's
//! cross-attention k and v into one `[layers * 2d, d]` weight, so the cross k/v of a window
//! is one GEMM. Convolution weights `[d, c, 3]` are already the `[d, 3c]` im2col matrix
//! (column `c * 3 + k`). Everything is FP16.

use crate::config::{ENCODER_POSITIONS, ModelDims};

/// One tensor of the exported file
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Entry {
    /// Name in the exported file
    pub name: String,
    /// Row-major shape
    pub shape: Vec<usize>,
}

impl Entry {
    fn new(name: impl Into<String>, shape: &[usize]) -> Self {
        Self {
            name: name.into(),
            shape: shape.to_vec(),
        }
    }

    /// Element count
    pub fn len(&self) -> usize {
        self.shape.iter().product()
    }

    /// Whether the tensor has no elements
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

fn norm(out: &mut Vec<Entry>, p: &str, d: usize) {
    out.push(Entry::new(format!("{p}.w"), &[d]));
    out.push(Entry::new(format!("{p}.b"), &[d]));
}

fn linear(out: &mut Vec<Entry>, p: &str, n: usize, k: usize) {
    out.push(Entry::new(format!("{p}.w"), &[n, k]));
    out.push(Entry::new(format!("{p}.b"), &[n]));
}

/// The per-layer linears and norms of encoder layer `i`
pub fn encoder_layer(i: usize, dims: &ModelDims) -> Vec<Entry> {
    let (d, ff) = (dims.d_model, dims.ffn);
    let p = |s: &str| format!("enc.{i}.{s}");
    let mut v = vec![];
    norm(&mut v, &p("ln1"), d);
    linear(&mut v, &p("qkv"), 3 * d, d);
    linear(&mut v, &p("o"), d, d);
    norm(&mut v, &p("ln2"), d);
    linear(&mut v, &p("fc1"), ff, d);
    linear(&mut v, &p("fc2"), d, ff);
    v
}

/// The per-layer linears and norms of decoder layer `i` (cross k/v live in `dec.xkv`)
pub fn decoder_layer(i: usize, dims: &ModelDims) -> Vec<Entry> {
    let (d, ff) = (dims.d_model, dims.ffn);
    let p = |s: &str| format!("dec.{i}.{s}");
    let mut v = vec![];
    norm(&mut v, &p("ln1"), d);
    linear(&mut v, &p("qkv"), 3 * d, d);
    linear(&mut v, &p("o"), d, d);
    norm(&mut v, &p("lnx"), d);
    linear(&mut v, &p("xq"), d, d);
    linear(&mut v, &p("xo"), d, d);
    norm(&mut v, &p("ln3"), d);
    linear(&mut v, &p("fc1"), ff, d);
    linear(&mut v, &p("fc2"), d, ff);
    v
}

/// Every tensor of an exported model, in a fixed order
pub fn all(dims: &ModelDims) -> Vec<Entry> {
    let (d, nm) = (dims.d_model, dims.n_mels);
    let mut v = vec![];
    linear(&mut v, "enc.conv1", d, 3 * nm);
    linear(&mut v, "enc.conv2", d, 3 * d);
    v.push(Entry::new("enc.pos", &[ENCODER_POSITIONS, d]));
    for i in 0..dims.encoder_layers {
        v.extend(encoder_layer(i, dims));
    }
    norm(&mut v, "enc.ln", d);
    v.push(Entry::new("dec.emb", &[dims.vocab, d]));
    v.push(Entry::new("dec.pos", &[dims.max_target_positions, d]));
    for i in 0..dims.decoder_layers {
        v.extend(decoder_layer(i, dims));
    }
    linear(&mut v, "dec.xkv", dims.decoder_layers * 2 * d, d);
    norm(&mut v, "dec.ln", d);
    v
}

#[cfg(test)]
mod tests {
    use super::*;

    fn turbo() -> ModelDims {
        ModelDims {
            d_model: 1280,
            heads: 20,
            ffn: 5120,
            encoder_layers: 32,
            decoder_layers: 4,
            n_mels: 128,
            vocab: 51866,
            max_target_positions: 448,
        }
    }

    #[test]
    fn turbo_parameter_count_matches_the_checkpoint() {
        // 809 M parameters (clean-room design §5.5); the export adds only the zero k biases
        let n: usize = all(&turbo()).iter().map(Entry::len).sum();
        let zero_k_biases = (32 + 4) * 1280 + 4 * 1280;
        let params = n - zero_k_biases;
        assert!(
            (808_000_000..810_000_000).contains(&params),
            "{params} parameters"
        );
    }

    #[test]
    fn names_are_unique() {
        let mut names: Vec<String> = all(&turbo()).into_iter().map(|e| e.name).collect();
        let n = names.len();
        names.sort();
        names.dedup();
        assert_eq!(names.len(), n);
    }
}
