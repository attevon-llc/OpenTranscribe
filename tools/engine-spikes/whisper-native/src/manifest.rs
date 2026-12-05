//! `manifest.json` of an exported model directory
//!
//! The manifest is the only description of a model the engine reads: dimensions, mel bins,
//! alignment heads (from `generation_config.json`), the special and suppressed tokens, the
//! source checkpoint and the SHA-256 of every file. Weights are loaded offline from the
//! directory it sits in.

use std::io::Read;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::config::{HeadsSource, ModelDims};
use crate::error::{Error, Result, read_json};
use crate::tokenizer::SpecialTokens;

/// The manifest format this build reads and writes
pub const FORMAT: &str = "ot-whisper/1";
/// The manifest's file name inside a model directory
pub const FILE_NAME: &str = "manifest.json";

/// The checkpoint an export came from
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Source {
    /// Hugging Face repository, e.g. `openai/whisper-large-v3-turbo`
    pub repo: String,
    /// The snapshot's commit
    pub revision: String,
    /// The weights' licence as the operator states it (the catalogue's licence column)
    pub license: Option<String>,
}

/// A file of the model directory
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FileEntry {
    /// Path relative to the manifest
    pub path: String,
    /// Lowercase hex SHA-256
    pub sha256: String,
    /// Size in bytes
    pub bytes: u64,
}

/// An exported model's description
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Manifest {
    /// [`FORMAT`]
    pub format: String,
    /// Where the weights came from
    pub source: Source,
    /// Model dimensions
    pub dims: ModelDims,
    /// `[decoder layer, head]` pairs whose cross-attention gives word timing
    pub alignment_heads: Vec<[usize; 2]>,
    /// Where the heads came from
    pub alignment_heads_source: HeadsSource,
    /// Special token ids
    pub tokens: SpecialTokens,
    /// faster-whisper's default suppressed tokens (`get_suppressed_tokens([-1])`)
    pub suppress_tokens: Vec<u32>,
    /// Suppressed at the first generated position (`suppress_blank`: blank and eot)
    pub begin_suppress_tokens: Vec<u32>,
    /// `weights.safetensors`, FP16 in the [`crate::layout`] names
    pub weights: FileEntry,
    /// `tokenizer.json`
    pub tokenizer: FileEntry,
}

impl Manifest {
    /// Reads and validates `dir/manifest.json`; file hashes are checked by [`Self::verify`]
    ///
    /// # Errors
    ///
    /// When the file is missing or malformed, the format is unknown, or a field disagrees
    /// with the dimensions
    pub fn load(dir: &Path) -> Result<Self> {
        let m: Self = read_json(&dir.join(FILE_NAME))?;
        m.validate()?;
        Ok(m)
    }

    /// Checks the manifest's fields against each other
    ///
    /// # Errors
    ///
    /// [`Error::Invalid`] naming the first inconsistency
    pub fn validate(&self) -> Result<()> {
        let d = &self.dims;
        let vocab = u32::try_from(d.vocab).map_err(|_| Error::invalid("vocab too large"))?;
        let bad = |what: &str| Err(Error::invalid(format!("{FILE_NAME}: {what}")));
        if self.format != FORMAT {
            return bad(&format!(
                "format {:?}, this build reads {FORMAT}",
                self.format
            ));
        }
        if self.alignment_heads.is_empty()
            || self
                .alignment_heads
                .iter()
                .any(|[l, h]| *l >= d.decoder_layers || *h >= d.heads)
        {
            return bad("alignment heads empty or outside the model");
        }
        let t = &self.tokens;
        let ids = [
            t.sot,
            t.eot,
            t.no_timestamps,
            t.no_speech,
            t.transcribe,
            t.translate,
            t.blank,
        ];
        if ids.iter().any(|&i| i >= vocab)
            || self.suppress_tokens.iter().any(|&i| i >= vocab)
            || self.begin_suppress_tokens.iter().any(|&i| i >= vocab)
            || t.languages.iter().any(|(_, i)| *i >= vocab)
        {
            return bad("a token id is outside the vocabulary");
        }
        if t.blank >= t.eot {
            return bad("the blank token is not a text token");
        }
        Ok(())
    }

    /// Recomputes the SHA-256 of the weights and tokenizer against the manifest
    ///
    /// # Errors
    ///
    /// [`Error::Checksum`] for a file whose hash differs, [`Error::Io`] for one that cannot
    /// be read
    pub fn verify(&self, dir: &Path) -> Result<()> {
        for f in [&self.weights, &self.tokenizer] {
            let path = dir.join(&f.path);
            let (sha256, _) = sha256_file(&path)?;
            if sha256 != f.sha256 {
                return Err(Error::Checksum {
                    path,
                    expected: f.sha256.clone(),
                    actual: sha256,
                });
            }
        }
        Ok(())
    }

    /// Path of a file entry inside `dir`
    pub fn path(dir: &Path, entry: &FileEntry) -> PathBuf {
        dir.join(&entry.path)
    }
}

/// Lowercase hex SHA-256 and size of a file, read in 1 MiB blocks
///
/// # Errors
///
/// [`Error::Io`] when the file cannot be read
pub fn sha256_file(path: &Path) -> Result<(String, u64)> {
    let mut f = std::fs::File::open(path).map_err(|e| Error::io(path, e))?;
    let mut h = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    let mut n = 0u64;
    loop {
        let k = f.read(&mut buf).map_err(|e| Error::io(path, e))?;
        if k == 0 {
            break;
        }
        h.update(&buf[..k]);
        n += k as u64;
    }
    Ok((hex(&h.finalize()), n))
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Writes `manifest.json` into `dir`
///
/// # Errors
///
/// [`Error::Io`] when the file cannot be written
pub fn write(dir: &Path, m: &Manifest) -> Result<()> {
    let path = dir.join(FILE_NAME);
    let text = serde_json::to_string_pretty(m).map_err(|source| Error::Json {
        path: path.clone(),
        source,
    })?;
    std::fs::write(&path, text + "\n").map_err(|e| Error::io(path, e))
}

#[cfg(test)]
mod tests {
    use super::*;

    pub(crate) fn sample() -> Manifest {
        Manifest {
            format: FORMAT.into(),
            source: Source {
                repo: "openai/whisper-large-v3-turbo".into(),
                revision: "41f01f3fe87f28c78e2fbf8b568835947dd65ed9".into(),
                license: Some("MIT".into()),
            },
            dims: ModelDims {
                d_model: 1280,
                heads: 20,
                ffn: 5120,
                encoder_layers: 32,
                decoder_layers: 4,
                n_mels: 128,
                vocab: 51866,
                max_target_positions: 448,
            },
            alignment_heads: vec![[2, 4], [3, 14]],
            alignment_heads_source: HeadsSource::GenerationConfig,
            tokens: SpecialTokens {
                sot: 50258,
                eot: 50257,
                no_timestamps: 50364,
                no_speech: 50363,
                sot_prev: 50362,
                sot_lm: 50361,
                transcribe: 50360,
                translate: 50359,
                blank: 220,
                languages: vec![("en".into(), 50259)],
            },
            suppress_tokens: vec![1, 2],
            begin_suppress_tokens: vec![220, 50257],
            weights: FileEntry {
                path: "weights.safetensors".into(),
                sha256: String::new(),
                bytes: 0,
            },
            tokenizer: FileEntry {
                path: "tokenizer.json".into(),
                sha256: String::new(),
                bytes: 0,
            },
        }
    }

    #[test]
    fn round_trips_through_a_directory() {
        let dir = tempfile::tempdir().expect("tempdir");
        let m = sample();
        write(dir.path(), &m).expect("write");
        assert_eq!(Manifest::load(dir.path()).expect("load"), m);
    }

    #[test]
    fn rejects_inconsistent_fields() {
        let mut m = sample();
        m.alignment_heads.push([4, 0]);
        assert!(m.validate().is_err(), "head in a layer the model lacks");
        let mut m = sample();
        m.format = "ot-whisper/0".into();
        assert!(m.validate().is_err(), "unknown format");
        let mut m = sample();
        m.suppress_tokens.push(51866);
        assert!(m.validate().is_err(), "token outside the vocabulary");
    }

    #[test]
    fn verify_catches_a_changed_file() {
        let dir = tempfile::tempdir().expect("tempdir");
        let mut m = sample();
        for (f, body) in [(&mut m.weights, "w"), (&mut m.tokenizer, "t")] {
            let p = dir.path().join(&f.path);
            std::fs::write(&p, body).expect("write");
            (f.sha256, f.bytes) = sha256_file(&p).expect("hash");
        }
        m.verify(dir.path()).expect("matching files verify");
        std::fs::write(dir.path().join("tokenizer.json"), "changed").expect("write");
        assert!(matches!(m.verify(dir.path()), Err(Error::Checksum { .. })));
    }

    #[test]
    fn sha256_of_a_known_string() {
        let dir = tempfile::tempdir().expect("tempdir");
        let p = dir.path().join("abc");
        std::fs::write(&p, "abc").expect("write");
        let (h, n) = sha256_file(&p).expect("hash");
        assert_eq!(n, 3);
        assert_eq!(
            h,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }
}
