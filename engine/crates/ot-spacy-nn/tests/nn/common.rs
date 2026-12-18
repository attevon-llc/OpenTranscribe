//! Reading the oracle goldens of `scripts/bench/spacy_oracle/dump_nn.py`.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use base64::Engine as _;
use ndarray::Array2;
use ot_spacy_nn::TokenFeatures;
use serde::Deserialize;

/// Test result with any error.
pub(crate) type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// The committed fixture directory.
pub(crate) fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures")
}

/// The unpacked `en_core_web_sm-3.8.0` directory, from `OT_SPACY_PACKAGE_DIR`. The tests that
/// need the model weights are `#[ignore]`d and fail loudly when run without it.
pub(crate) fn package_dir() -> TestResult<PathBuf> {
    let dir = std::env::var_os("OT_SPACY_PACKAGE_DIR")
        .map(PathBuf::from)
        .unwrap_or_default();
    if !dir.join("tok2vec/model").is_file() {
        return Err(
            "set OT_SPACY_PACKAGE_DIR to an unpacked en_core_web_sm-3.8.0 directory".into(),
        );
    }
    Ok(dir)
}

#[derive(Debug, Deserialize)]
pub(crate) struct GoldenToken {
    pub is_space: bool,
}

#[derive(Debug, Deserialize)]
pub(crate) struct GoldenStep {
    pub action: usize,
    #[serde(default)]
    pub valid: Vec<usize>,
    #[serde(default)]
    pub scores: String,
}

#[derive(Debug, Deserialize)]
pub(crate) struct GoldenParse {
    pub heads: Vec<usize>,
    pub deps: Vec<String>,
}

#[derive(Debug, Deserialize)]
pub(crate) struct Golden {
    pub id: String,
    pub tokens: Vec<GoldenToken>,
    pub attrs: BTreeMap<String, Vec<u64>>,
    #[serde(default)]
    pub tok2vec: BTreeMap<String, String>,
    #[serde(default)]
    pub tagger_scores: String,
    pub tags: Vec<String>,
    #[serde(default)]
    pub parser_tokvecs: String,
    pub parser_steps: Vec<GoldenStep>,
    pub parse_projective: GoldenParse,
    pub heads: Vec<usize>,
    pub deps: Vec<String>,
    pub sent_starts: Vec<i8>,
    #[serde(default)]
    pub ner_tok2vec: BTreeMap<String, String>,
    pub ner_steps: Vec<GoldenStep>,
    pub ents: Vec<(usize, usize, String)>,
}

impl Golden {
    /// The token features `ot-spacy` will supply, as the oracle recorded them.
    pub(crate) fn features(&self) -> Vec<TokenFeatures> {
        let col = |name: &str, i: usize| self.attrs[name][i];
        (0..self.attrs["NORM"].len())
            .map(|i| TokenFeatures {
                norm: col("NORM", i),
                prefix: col("PREFIX", i),
                suffix: col("SUFFIX", i),
                shape: col("SHAPE", i),
                spacy: col("SPACY", i) != 0,
                is_space: col("IS_SPACE", i) != 0,
            })
            .collect()
    }

    pub(crate) fn is_space(&self) -> Vec<bool> {
        self.tokens.iter().map(|t| t.is_space).collect()
    }
}

/// A set of goldens.
#[derive(Clone, Copy, Debug)]
pub(crate) enum Set {
    /// The committed in-house strings (`tests/fixtures/goldens`); runs everywhere.
    InHouse,
    /// Earnings-21 speaker turns (CC BY-SA 4.0 text, not committed): read from
    /// `OT_SPACY_E21_GOLDENS` or [`E21_GOLDENS`], checked against the committed
    /// `tests/fixtures/e21-goldens.sha256`.
    Earnings21,
}

/// Where `dump_nn.py --earnings21 DIR --goldens 17` output lives in the main checkout
/// (git-ignored `benchmark/`).
pub(crate) const E21_GOLDENS: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../../benchmark/model_parity/spacy-nn/goldens"
);

fn sha256_hex(bytes: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    Sha256::digest(bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// Every golden of a set, sorted by file name, after checking each file against the set's
/// sha256 manifest (and that the directory holds no other golden).
pub(crate) fn goldens(set: Set) -> TestResult<Vec<Golden>> {
    let (dir, manifest) = match set {
        Set::InHouse => {
            let dir = fixtures().join("goldens");
            let manifest = dir.join("MANIFEST.sha256");
            (dir, manifest)
        }
        Set::Earnings21 => (
            std::env::var_os("OT_SPACY_E21_GOLDENS")
                .map_or_else(|| PathBuf::from(E21_GOLDENS), PathBuf::from),
            fixtures().join("e21-goldens.sha256"),
        ),
    };
    if !dir.is_dir() {
        return Err(format!(
            "{} is missing: run scripts/bench/spacy_oracle/dump_nn.py --earnings21 <dir> --goldens 17 \
             --out {} or set OT_SPACY_E21_GOLDENS",
            dir.display(),
            dir.display()
        )
        .into());
    }
    let mut want: Vec<(String, String)> = std::fs::read_to_string(&manifest)?
        .lines()
        .filter_map(|l| l.split_once("  "))
        .map(|(hash, name)| (name.to_owned(), hash.to_owned()))
        .collect();
    want.sort();
    let mut names: Vec<String> = std::fs::read_dir(&dir)?
        .filter_map(|e| e.ok().map(|e| e.file_name().to_string_lossy().into_owned()))
        .filter(|n| n.ends_with(".json") && n != "params.sha256.json")
        .collect();
    names.sort();
    let listed: Vec<&String> = want.iter().map(|(n, _)| n).collect();
    if names.iter().collect::<Vec<_>>() != listed || names.is_empty() {
        return Err(format!(
            "{}: files {names:?} do not match the manifest",
            dir.display()
        )
        .into());
    }
    let mut out = Vec::with_capacity(want.len());
    for (name, hash) in &want {
        let bytes = std::fs::read(dir.join(name))?;
        if sha256_hex(&bytes) != *hash {
            return Err(
                format!("{}/{name}: sha256 differs from the manifest", dir.display()).into(),
            );
        }
        out.push(serde_json::from_slice(&bytes)?);
    }
    Ok(out)
}

/// A base64 little-endian float32 array.
pub(crate) fn floats(b64: &str) -> TestResult<Vec<f32>> {
    let bytes = base64::engine::general_purpose::STANDARD.decode(b64)?;
    Ok(bytes
        .chunks_exact(4)
        .map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]]))
        .collect())
}

/// A base64 array as `(rows, cols)`.
pub(crate) fn matrix(b64: &str, cols: usize) -> TestResult<Array2<f32>> {
    let data = floats(b64)?;
    let rows = data.len() / cols;
    Ok(Array2::from_shape_vec((rows, cols), data)?)
}

/// How close two arrays are.
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct Agreement {
    /// `||a - b|| / ||b||`.
    pub rel_l2: f64,
    /// Elements equal bit for bit.
    pub identical: usize,
    /// Elements compared.
    pub total: usize,
}

pub(crate) fn agreement(ours: &[f32], oracle: &[f32]) -> TestResult<Agreement> {
    if ours.len() != oracle.len() {
        return Err(format!("length {} against {}", ours.len(), oracle.len()).into());
    }
    let (mut diff, mut norm) = (0.0_f64, 0.0_f64);
    let mut identical = 0;
    for (a, b) in ours.iter().zip(oracle) {
        diff += (f64::from(*a) - f64::from(*b)).powi(2);
        norm += f64::from(*b).powi(2);
        identical += usize::from(a.to_bits() == b.to_bits());
    }
    Ok(Agreement {
        rel_l2: if norm == 0.0 {
            diff.sqrt()
        } else {
            (diff / norm).sqrt()
        },
        identical,
        total: ours.len(),
    })
}
