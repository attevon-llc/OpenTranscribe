//! An exported model's weights on the device
//!
//! `weights.safetensors` (written by `xtask export-whisper` in the [`crate::layout`] names) is
//! read once and every tensor uploaded into one arena, checked by name, shape and dtype
//! against the layout the manifest's dimensions imply. The structure follows mimizuku's
//! `Loader` / `EncLayer` / `DecLayer` (`src/model.rs` at 0a0aced).

use std::path::Path;
use std::sync::Arc;

use cudakit::cudarc::driver::CudaStream;
use safetensors::{Dtype, SafeTensors};

use super::mem::{Arena, Buf};
use crate::error::{Error, Result};
use crate::layout;
use crate::manifest::Manifest;

/// A layer norm's weight and bias
#[derive(Clone, Copy)]
pub struct Norm {
    /// `[d]`
    pub w: Buf<u16>,
    /// `[d]`
    pub b: Buf<u16>,
}

/// A linear layer: weight `[n, k]`, bias `[n]`
#[derive(Clone, Copy)]
pub struct Linear {
    /// `[n, k]`, row-major FP16
    pub w: Buf<u16>,
    /// `[n]`
    pub b: Buf<u16>,
    /// Outputs
    pub n: usize,
    /// Inputs
    pub k: usize,
}

/// One encoder block
#[derive(Clone, Copy)]
pub struct EncoderLayer {
    /// Before self-attention
    pub ln1: Norm,
    /// Fused q, k, v
    pub qkv: Linear,
    /// Attention output
    pub o: Linear,
    /// Before the MLP
    pub ln2: Norm,
    /// MLP in
    pub fc1: Linear,
    /// MLP out
    pub fc2: Linear,
}

/// One decoder block (its cross k/v projection lives in [`Weights::xkv`])
#[derive(Clone, Copy)]
pub struct DecoderLayer {
    /// Before self-attention
    pub ln1: Norm,
    /// Fused q, k, v
    pub qkv: Linear,
    /// Self-attention output
    pub o: Linear,
    /// Before cross-attention
    pub lnx: Norm,
    /// Cross-attention query
    pub xq: Linear,
    /// Cross-attention output
    pub xo: Linear,
    /// Before the MLP
    pub ln3: Norm,
    /// MLP in
    pub fc1: Linear,
    /// MLP out
    pub fc2: Linear,
}

/// Every weight of the model, on the device
pub struct Weights {
    /// conv1 as `[d, 3 n_mels]`
    pub conv1: Linear,
    /// conv2 as `[d, 3 d]`
    pub conv2: Linear,
    /// Sinusoidal positions `[1500, d]`
    pub enc_pos: Buf<u16>,
    /// Encoder blocks
    pub enc: Vec<EncoderLayer>,
    /// Final encoder norm
    pub enc_ln: Norm,
    /// Token embedding `[vocab, d]`, also the output projection
    pub emb: Buf<u16>,
    /// Learned positions `[max_target_positions, d]`
    pub dec_pos: Buf<u16>,
    /// Decoder blocks
    pub dec: Vec<DecoderLayer>,
    /// Every decoder layer's cross k and v: `[layers * 2d, d]`
    pub xkv: Linear,
    /// Final decoder norm
    pub dec_ln: Norm,
    _arena: Arena,
}

struct Placed<'a> {
    st: SafeTensors<'a>,
    arena: Arena,
    stream: &'a Arc<CudaStream>,
}

impl Placed<'_> {
    fn tensor(&mut self, name: &str, shape: &[usize]) -> Result<Buf<u16>> {
        let t = self.st.tensor(name)?;
        if t.dtype() != Dtype::F16 || t.shape() != shape {
            return Err(Error::invalid(format!(
                "weights.safetensors: {name} is {:?} {:?}, expected F16 {shape:?}",
                t.dtype(),
                t.shape()
            )));
        }
        let host: Vec<u16> = t
            .data()
            .as_chunks::<2>()
            .0
            .iter()
            .map(|&c| u16::from_le_bytes(c))
            .collect();
        self.arena.upload(self.stream, &host)
    }

    fn norm(&mut self, p: &str, d: usize) -> Result<Norm> {
        Ok(Norm {
            w: self.tensor(&format!("{p}.w"), &[d])?,
            b: self.tensor(&format!("{p}.b"), &[d])?,
        })
    }

    fn linear(&mut self, p: &str, n: usize, k: usize) -> Result<Linear> {
        Ok(Linear {
            w: self.tensor(&format!("{p}.w"), &[n, k])?,
            b: self.tensor(&format!("{p}.b"), &[n])?,
            n,
            k,
        })
    }
}

impl Weights {
    /// Uploads `dir/weights.safetensors` of a loaded manifest
    ///
    /// # Errors
    ///
    /// When the file is unreadable, a tensor is missing or mis-shaped, or the upload fails
    pub fn load(dir: &Path, m: &Manifest, stream: &Arc<CudaStream>) -> Result<Self> {
        let p = Manifest::path(dir, &m.weights);
        let bytes = std::fs::read(&p).map_err(|e| Error::io(&p, e))?;
        let d = &m.dims;
        let entries = layout::all(d);
        let need: usize = entries
            .iter()
            .map(|e| (2 * e.len()).next_multiple_of(super::mem::ALIGN))
            .sum();
        let mut w = Placed {
            st: SafeTensors::deserialize(&bytes)?,
            arena: Arena::new(stream, need)?,
            stream,
        };
        if w.st.len() != entries.len() {
            return Err(Error::invalid(format!(
                "weights.safetensors has {} tensors, the layout {}",
                w.st.len(),
                entries.len()
            )));
        }
        let (dm, ff, nm) = (d.d_model, d.ffn, d.n_mels);
        let mut enc = vec![];
        for i in 0..d.encoder_layers {
            let p = |s: &str| format!("enc.{i}.{s}");
            enc.push(EncoderLayer {
                ln1: w.norm(&p("ln1"), dm)?,
                qkv: w.linear(&p("qkv"), 3 * dm, dm)?,
                o: w.linear(&p("o"), dm, dm)?,
                ln2: w.norm(&p("ln2"), dm)?,
                fc1: w.linear(&p("fc1"), ff, dm)?,
                fc2: w.linear(&p("fc2"), dm, ff)?,
            });
        }
        let mut dec = vec![];
        for i in 0..d.decoder_layers {
            let p = |s: &str| format!("dec.{i}.{s}");
            dec.push(DecoderLayer {
                ln1: w.norm(&p("ln1"), dm)?,
                qkv: w.linear(&p("qkv"), 3 * dm, dm)?,
                o: w.linear(&p("o"), dm, dm)?,
                lnx: w.norm(&p("lnx"), dm)?,
                xq: w.linear(&p("xq"), dm, dm)?,
                xo: w.linear(&p("xo"), dm, dm)?,
                ln3: w.norm(&p("ln3"), dm)?,
                fc1: w.linear(&p("fc1"), ff, dm)?,
                fc2: w.linear(&p("fc2"), dm, ff)?,
            });
        }
        Ok(Self {
            conv1: w.linear("enc.conv1", dm, 3 * nm)?,
            conv2: w.linear("enc.conv2", dm, 3 * dm)?,
            enc_pos: w.tensor("enc.pos", &[crate::config::ENCODER_POSITIONS, dm])?,
            enc,
            enc_ln: w.norm("enc.ln", dm)?,
            emb: w.tensor("dec.emb", &[d.vocab, dm])?,
            dec_pos: w.tensor("dec.pos", &[d.max_target_positions, dm])?,
            dec,
            xkv: w.linear("dec.xkv", d.decoder_layers * 2 * dm, dm)?,
            dec_ln: w.norm("dec.ln", dm)?,
            _arena: w.arena,
        })
    }
}
