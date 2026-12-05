//! `xtask export-whisper`: a Hugging Face Whisper snapshot to an exported model directory
//!
//! Reads `config.json`, `generation_config.json`, `tokenizer.json` and `model.safetensors`
//! (or the shards of `model.safetensors.index.json`) from a snapshot in the offline Hugging
//! Face cache, writes `weights.safetensors` in the [`crate::layout`] names (FP16; FP32 and
//! BF16 checkpoints are rounded to nearest even), copies the tokenizer, and writes the
//! manifest with SHA-256 of both files. No network access.

use std::collections::HashMap;
use std::path::{Path, PathBuf};

use half::{bf16, f16};
use safetensors::tensor::TensorView;
use safetensors::{Dtype, SafeTensors};

use crate::config::{self, ModelDims};
use crate::error::{Error, Result, read_json};
use crate::layout;
use crate::manifest::{self, FileEntry, Manifest, Source};
use crate::tokenizer::WhisperTokenizer;

/// File names inside an exported directory
pub const WEIGHTS: &str = "weights.safetensors";
/// The copied tokenizer
pub const TOKENIZER: &str = "tokenizer.json";

/// A snapshot directory in the Hugging Face hub cache, offline
///
/// The cache layout is `hub/models--{org}--{name}/refs/{ref}` holding a commit and
/// `snapshots/{commit}/` holding the files (huggingface_hub "Manage the cache" guide). The
/// `hf-hub` crate implements the same lookup but brings an HTTP client this offline tool
/// never uses, so the three path joins are done here.
///
/// # Errors
///
/// When the repository or ref is not in the cache
pub fn resolve_snapshot(hub: &Path, repo: &str, reference: &str) -> Result<(PathBuf, String)> {
    let dir = hub.join(format!("models--{}", repo.replace('/', "--")));
    let rev = if reference.len() == 40 && reference.chars().all(|c| c.is_ascii_hexdigit()) {
        reference.to_string()
    } else {
        let r = dir.join("refs").join(reference);
        std::fs::read_to_string(&r)
            .map_err(|e| Error::io(&r, e))?
            .trim()
            .to_string()
    };
    let snapshot = dir.join("snapshots").join(&rev);
    if !snapshot.is_dir() {
        return Err(Error::invalid(format!(
            "{}: not in the cache; download the snapshot first",
            snapshot.display()
        )));
    }
    Ok((snapshot, rev))
}

/// The checkpoint's tensors, from one file or the shards of an index
struct Checkpoint {
    files: Vec<Vec<u8>>,
    /// tensor name to the file holding it
    index: HashMap<String, usize>,
}

#[derive(serde::Deserialize)]
struct ShardIndex {
    weight_map: HashMap<String, String>,
}

impl Checkpoint {
    fn open(dir: &Path) -> Result<Self> {
        let index_path = dir.join("model.safetensors.index.json");
        let shards: Vec<String> = if index_path.exists() {
            let idx: ShardIndex = read_json(&index_path)?;
            let mut s: Vec<String> = idx.weight_map.into_values().collect();
            s.sort();
            s.dedup();
            s
        } else {
            vec!["model.safetensors".into()]
        };
        let mut files = vec![];
        let mut index = HashMap::new();
        for (i, name) in shards.iter().enumerate() {
            let p = dir.join(name);
            files.push(std::fs::read(&p).map_err(|e| Error::io(&p, e))?);
            let (_, meta) = SafeTensors::read_metadata(&files[i])?;
            for t in meta.tensors().into_keys() {
                index.insert(t, i);
            }
        }
        Ok(Self { files, index })
    }

    fn tensor(&self, name: &str) -> Result<TensorView<'_>> {
        let i = *self
            .index
            .get(name)
            .ok_or_else(|| Error::invalid(format!("checkpoint has no tensor {name}")))?;
        Ok(SafeTensors::deserialize(&self.files[i])?.tensor(name)?)
    }
}

/// One piece of an exported tensor
#[derive(Debug, Clone, PartialEq, Eq)]
enum Part {
    /// A checkpoint tensor, flattened
    T(String),
    /// Zeros: the k bias Whisper does not have
    Zeros(usize),
}

fn t(name: impl Into<String>) -> Part {
    Part::T(name.into())
}

/// The checkpoint tensors each exported tensor is concatenated from
fn sources(dims: &ModelDims) -> HashMap<String, Vec<Part>> {
    let d = dims.d_model;
    let mut m: HashMap<String, Vec<Part>> = HashMap::new();
    let mut put_lin = |ours: &str, hf: &str| {
        m.insert(format!("{ours}.w"), vec![t(format!("{hf}.weight"))]);
        m.insert(format!("{ours}.b"), vec![t(format!("{hf}.bias"))]);
    };
    put_lin("enc.conv1", "model.encoder.conv1");
    put_lin("enc.conv2", "model.encoder.conv2");
    put_lin("enc.ln", "model.encoder.layer_norm");
    put_lin("dec.ln", "model.decoder.layer_norm");
    for i in 0..dims.encoder_layers {
        let (o, h) = (format!("enc.{i}"), format!("model.encoder.layers.{i}"));
        put_lin(&format!("{o}.ln1"), &format!("{h}.self_attn_layer_norm"));
        put_lin(&format!("{o}.o"), &format!("{h}.self_attn.out_proj"));
        put_lin(&format!("{o}.ln2"), &format!("{h}.final_layer_norm"));
        put_lin(&format!("{o}.fc1"), &format!("{h}.fc1"));
        put_lin(&format!("{o}.fc2"), &format!("{h}.fc2"));
    }
    for i in 0..dims.decoder_layers {
        let (o, h) = (format!("dec.{i}"), format!("model.decoder.layers.{i}"));
        put_lin(&format!("{o}.ln1"), &format!("{h}.self_attn_layer_norm"));
        put_lin(&format!("{o}.o"), &format!("{h}.self_attn.out_proj"));
        put_lin(&format!("{o}.lnx"), &format!("{h}.encoder_attn_layer_norm"));
        put_lin(&format!("{o}.xq"), &format!("{h}.encoder_attn.q_proj"));
        put_lin(&format!("{o}.xo"), &format!("{h}.encoder_attn.out_proj"));
        put_lin(&format!("{o}.ln3"), &format!("{h}.final_layer_norm"));
        put_lin(&format!("{o}.fc1"), &format!("{h}.fc1"));
        put_lin(&format!("{o}.fc2"), &format!("{h}.fc2"));
    }
    let qkv = |m: &mut HashMap<String, Vec<Part>>, o: String, h: String| {
        let p = |s: &str| t(format!("{h}.{s}"));
        m.insert(
            format!("{o}.w"),
            vec![p("q_proj.weight"), p("k_proj.weight"), p("v_proj.weight")],
        );
        m.insert(
            format!("{o}.b"),
            vec![p("q_proj.bias"), Part::Zeros(d), p("v_proj.bias")],
        );
    };
    for i in 0..dims.encoder_layers {
        qkv(
            &mut m,
            format!("enc.{i}.qkv"),
            format!("model.encoder.layers.{i}.self_attn"),
        );
    }
    for i in 0..dims.decoder_layers {
        qkv(
            &mut m,
            format!("dec.{i}.qkv"),
            format!("model.decoder.layers.{i}.self_attn"),
        );
    }
    let (mut xw, mut xb) = (vec![], vec![]);
    for i in 0..dims.decoder_layers {
        let h = format!("model.decoder.layers.{i}.encoder_attn");
        xw.push(t(format!("{h}.k_proj.weight")));
        xw.push(t(format!("{h}.v_proj.weight")));
        xb.push(Part::Zeros(d));
        xb.push(t(format!("{h}.v_proj.bias")));
    }
    m.insert("dec.xkv.w".into(), xw);
    m.insert("dec.xkv.b".into(), xb);
    m.insert(
        "enc.pos".into(),
        vec![t("model.encoder.embed_positions.weight")],
    );
    m.insert(
        "dec.emb".into(),
        vec![t("model.decoder.embed_tokens.weight")],
    );
    m.insert(
        "dec.pos".into(),
        vec![t("model.decoder.embed_positions.weight")],
    );
    m
}

/// A checkpoint tensor's values as FP16 little-endian bytes
fn to_f16_bytes(v: &TensorView<'_>, name: &str) -> Result<Vec<u8>> {
    let data = v.data();
    let from = |f: fn(&[u8]) -> f32, width: usize| -> Vec<u8> {
        data.chunks_exact(width)
            .flat_map(|c| f16::from_f32(f(c)).to_le_bytes())
            .collect()
    };
    match v.dtype() {
        Dtype::F16 => Ok(data.to_vec()),
        Dtype::F32 => Ok(from(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]]), 4)),
        Dtype::BF16 => Ok(from(|c| bf16::from_le_bytes([c[0], c[1]]).to_f32(), 2)),
        other => Err(Error::invalid(format!(
            "{name}: unsupported dtype {other:?}"
        ))),
    }
}

/// Concatenates the parts of one exported tensor, checking the element count
fn assemble(ck: &Checkpoint, entry: &layout::Entry, parts: &[Part]) -> Result<Vec<u8>> {
    let mut out = Vec::with_capacity(entry.len() * 2);
    for p in parts {
        match p {
            Part::Zeros(n) => out.resize(out.len() + 2 * n, 0),
            Part::T(name) => out.extend(to_f16_bytes(&ck.tensor(name)?, name)?),
        }
    }
    if out.len() != entry.len() * 2 {
        return Err(Error::invalid(format!(
            "{}: {} values from the checkpoint, the layout needs {:?}",
            entry.name,
            out.len() / 2,
            entry.shape
        )));
    }
    Ok(out)
}

/// What `export` needs besides the snapshot
pub struct ExportRequest<'a> {
    /// Snapshot directory
    pub snapshot: &'a Path,
    /// Output directory, created if absent
    pub out: &'a Path,
    /// Recorded in the manifest
    pub source: Source,
}

/// Exports a snapshot; returns the written manifest
///
/// # Errors
///
/// When an input is missing, a tensor is missing or mis-shaped, or a file cannot be written
pub fn export(req: &ExportRequest<'_>) -> Result<Manifest> {
    let (dims, gen_cfg) = config::load_snapshot(req.snapshot)?;
    let (alignment_heads, alignment_heads_source) = config::alignment_heads(&gen_cfg, &dims)?;
    let tok_src = req.snapshot.join(TOKENIZER);
    let tokenizer = WhisperTokenizer::from_file(&tok_src, &gen_cfg.lang_to_id)?;
    let tokens = tokenizer.special().clone();
    if tokens.sot != gen_cfg.decoder_start_token_id
        || tokens.eot != gen_cfg.eos_token_id
        || tokens.no_timestamps != gen_cfg.no_timestamps_token_id
    {
        return Err(Error::invalid(
            "tokenizer.json and generation_config.json disagree on special tokens",
        ));
    }
    let ck = Checkpoint::open(req.snapshot)?;
    let src = sources(&dims);
    let entries = layout::all(&dims);
    let mut tensors = Vec::with_capacity(entries.len());
    for e in &entries {
        let parts = src
            .get(&e.name)
            .ok_or_else(|| Error::invalid(format!("no source for {}", e.name)))?;
        tensors.push((e, assemble(&ck, e, parts)?));
    }
    drop(ck);
    std::fs::create_dir_all(req.out).map_err(|e| Error::io(req.out, e))?;
    let weights_path = req.out.join(WEIGHTS);
    let views = tensors
        .iter()
        .map(|(e, bytes)| {
            Ok((
                e.name.clone(),
                TensorView::new(Dtype::F16, e.shape.clone(), bytes)?,
            ))
        })
        .collect::<Result<Vec<_>>>()?;
    safetensors::serialize_to_file(views, None, &weights_path)?;
    let tok_dst = req.out.join(TOKENIZER);
    std::fs::copy(&tok_src, &tok_dst).map_err(|e| Error::io(&tok_dst, e))?;
    let entry = |path: &Path, name: &str| -> Result<FileEntry> {
        let (sha256, bytes) = manifest::sha256_file(path)?;
        Ok(FileEntry {
            path: name.into(),
            sha256,
            bytes,
        })
    };
    let m = Manifest {
        format: manifest::FORMAT.into(),
        source: req.source.clone(),
        dims,
        alignment_heads,
        alignment_heads_source,
        suppress_tokens: tokenizer.suppressed_tokens()?,
        begin_suppress_tokens: vec![tokens.blank, tokens.eot],
        tokens,
        weights: entry(&weights_path, WEIGHTS)?,
        tokenizer: entry(&tok_dst, TOKENIZER)?,
    };
    m.validate()?;
    manifest::write(req.out, &m)?;
    Ok(m)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dims() -> ModelDims {
        ModelDims {
            d_model: 128,
            heads: 2,
            ffn: 256,
            encoder_layers: 2,
            decoder_layers: 2,
            n_mels: 80,
            vocab: 64,
            max_target_positions: 16,
        }
    }

    #[test]
    fn every_layout_tensor_has_a_source() {
        let src = sources(&dims());
        let names: Vec<String> = layout::all(&dims()).into_iter().map(|e| e.name).collect();
        for n in &names {
            assert!(src.contains_key(n), "no source for {n}");
        }
        assert_eq!(
            src.len(),
            names.len(),
            "sources for tensors the layout lacks"
        );
    }

    #[test]
    fn fused_qkv_has_a_zero_k_bias_and_cross_kv_interleaves_layers() {
        let src = sources(&dims());
        let b = &src["enc.0.qkv.b"];
        assert_eq!(b[1], Part::Zeros(128));
        let xw = &src["dec.xkv.w"];
        assert_eq!(
            xw[..3],
            [
                t("model.decoder.layers.0.encoder_attn.k_proj.weight"),
                t("model.decoder.layers.0.encoder_attn.v_proj.weight"),
                t("model.decoder.layers.1.encoder_attn.k_proj.weight"),
            ]
        );
    }

    #[test]
    fn conversions_round_to_fp16() {
        let f32s: Vec<u8> = [1.0f32, 65520.0, 1.0e-8]
            .iter()
            .flat_map(|v| v.to_le_bytes())
            .collect();
        let v = TensorView::new(Dtype::F32, vec![3], &f32s).expect("view");
        let out = to_f16_bytes(&v, "x").expect("convert");
        let halves: Vec<f16> = out
            .as_chunks::<2>()
            .0
            .iter()
            .map(|&c| f16::from_le_bytes(c))
            .collect();
        assert_eq!(halves[0], f16::ONE);
        assert!(halves[1].is_infinite(), "65520 rounds to infinity in fp16");
        assert_eq!(halves[2], f16::ZERO, "underflow");
        let i8s = [0u8; 2];
        let v = TensorView::new(Dtype::I8, vec![2], &i8s).expect("view");
        assert!(to_f16_bytes(&v, "x").is_err());
    }

    #[test]
    fn resolves_a_cached_snapshot_by_ref() {
        let hub = tempfile::tempdir().expect("tempdir");
        let rev = "41f01f3fe87f28c78e2fbf8b568835947dd65ed9";
        let repo = hub.path().join("models--openai--whisper-large-v3-turbo");
        std::fs::create_dir_all(repo.join("refs")).expect("mkdir");
        std::fs::create_dir_all(repo.join("snapshots").join(rev)).expect("mkdir");
        std::fs::write(repo.join("refs/main"), format!("{rev}\n")).expect("write");
        let (dir, got) =
            resolve_snapshot(hub.path(), "openai/whisper-large-v3-turbo", "main").expect("resolve");
        assert_eq!(got, rev);
        assert!(dir.ends_with(rev));
        assert!(resolve_snapshot(hub.path(), "openai/whisper-large-v3", "main").is_err());
    }
}
