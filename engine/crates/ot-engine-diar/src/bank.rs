//! Speaker bank files: the safetensors container, the JSONL rows and the key id, in the layout
//! `scripts/bench/speaker_bank/` (Python) writes and reads (plan A.4.2, the speaker clustering design notes).
//!
//! The format is the one `safetensors` documents: an 8-byte header length, a JSON header with
//! the tensor table and a string-to-string `__metadata__` map, then raw little-endian data
//! (<https://docs.rs/safetensors/0.8.0/safetensors/>, `serialize` and `SafeTensors::deserialize`).
//! Bank files are small (tens of megabytes at most), so they are read into memory; the mapped
//! reader `ot_whisper::st` exists for multi-gigabyte checkpoints and would pull the Whisper
//! crate into the diarization one.
//!
//! The key id is the first 16 hex of the sha256 of the canonical JSON (sorted keys, compact) of
//! the identity block. `serde_json` without `preserve_order` keeps object keys sorted, which is
//! Python's `json.dumps(sort_keys=True, separators=(",", ":"))` for the strings and numbers used
//! here; the tests pin the digest of the released policy against the Python side's value.

use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::io::Write;
use std::path::Path;

use safetensors::tensor::TensorView;
use safetensors::{Dtype, SafeTensors};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use thiserror::Error;

/// Schema id stored in every file's safetensors metadata.
pub const ROWS_SCHEMA: &str = "ot-speaker-bank-rows/v1";
/// Schema id of a `KEY.json`.
pub(crate) const KEY_SCHEMA: &str = "ot-speaker-bank-key/v1";

/// The extraction policy version this code writes (`keys.POLICIES` on the Python side).
pub(crate) const POLICY_VERSION: u64 = 1;

/// A bank file that cannot be read, written or accepted.
#[derive(Debug, Error)]
pub enum BankError {
    /// The safetensors header or data is malformed.
    #[error("safetensors: {0}")]
    Format(#[from] safetensors::SafeTensorError),
    /// A JSON document is malformed.
    #[error("json: {0}")]
    Json(#[from] serde_json::Error),
    /// A file could not be read or written.
    #[error("{path}: {source}")]
    Io {
        /// The file.
        path: String,
        /// The cause.
        source: std::io::Error,
    },
    /// The path exists: a bank file is never overwritten.
    #[error("{0} exists; a bank file is never overwritten")]
    Exists(String),
    /// The content does not satisfy the bank's invariants.
    #[error("{0}")]
    Invalid(String),
}

/// The values of one tensor, in the dtypes the bank uses.
#[derive(Debug, Clone, PartialEq)]
pub enum TensorData {
    /// `U8`: binarised segmentation.
    U8(Vec<u8>),
    /// `U16`: window counts.
    U16(Vec<u16>),
    /// `I32`: cluster ids.
    I32(Vec<i32>),
    /// `I64`: index arrays.
    I64(Vec<i64>),
    /// `F32`: embeddings.
    F32(Vec<f32>),
    /// `F64`: times and PLDA stages.
    F64(Vec<f64>),
}

impl TensorData {
    fn dtype(&self) -> Dtype {
        match self {
            Self::U8(_) => Dtype::U8,
            Self::U16(_) => Dtype::U16,
            Self::I32(_) => Dtype::I32,
            Self::I64(_) => Dtype::I64,
            Self::F32(_) => Dtype::F32,
            Self::F64(_) => Dtype::F64,
        }
    }

    fn len(&self) -> usize {
        match self {
            Self::U8(v) => v.len(),
            Self::U16(v) => v.len(),
            Self::I32(v) => v.len(),
            Self::I64(v) => v.len(),
            Self::F32(v) => v.len(),
            Self::F64(v) => v.len(),
        }
    }

    fn to_le_bytes(&self) -> Vec<u8> {
        match self {
            Self::U8(v) => v.clone(),
            Self::U16(v) => v.iter().flat_map(|x| x.to_le_bytes()).collect(),
            Self::I32(v) => v.iter().flat_map(|x| x.to_le_bytes()).collect(),
            Self::I64(v) => v.iter().flat_map(|x| x.to_le_bytes()).collect(),
            Self::F32(v) => v.iter().flat_map(|x| x.to_le_bytes()).collect(),
            Self::F64(v) => v.iter().flat_map(|x| x.to_le_bytes()).collect(),
        }
    }

    fn from_le_bytes(dtype: Dtype, bytes: &[u8]) -> Result<Self, BankError> {
        fn chunks<const N: usize, T>(b: &[u8], f: fn([u8; N]) -> T) -> Vec<T> {
            b.chunks_exact(N)
                .filter_map(|c| <[u8; N]>::try_from(c).ok().map(f))
                .collect()
        }
        Ok(match dtype {
            Dtype::U8 => Self::U8(bytes.to_vec()),
            Dtype::U16 => Self::U16(chunks(bytes, u16::from_le_bytes)),
            Dtype::I32 => Self::I32(chunks(bytes, i32::from_le_bytes)),
            Dtype::I64 => Self::I64(chunks(bytes, i64::from_le_bytes)),
            Dtype::F32 => Self::F32(chunks(bytes, f32::from_le_bytes)),
            Dtype::F64 => Self::F64(chunks(bytes, f64::from_le_bytes)),
            other => {
                return Err(BankError::Invalid(format!(
                    "dtype {other:?} is not one the bank stores"
                )));
            }
        })
    }
}

/// One named tensor: a shape and its row-major values.
#[derive(Debug, Clone, PartialEq)]
pub struct Tensor {
    /// Extent of each axis.
    pub shape: Vec<usize>,
    /// The values, `shape.iter().product()` of them.
    pub data: TensorData,
}

impl Tensor {
    /// A tensor, checked: the value count must equal the product of the shape.
    ///
    /// # Errors
    ///
    /// [`BankError::Invalid`] when the counts differ.
    pub fn new(shape: Vec<usize>, data: TensorData) -> Result<Self, BankError> {
        let expected: usize = shape.iter().product();
        if expected != data.len() {
            return Err(BankError::Invalid(format!(
                "shape {shape:?} needs {expected} values, got {}",
                data.len()
            )));
        }
        Ok(Self { shape, data })
    }
}

/// One bank file: tensors by name plus the header's string metadata.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct BankFile {
    /// The tensors, by name.
    pub tensors: BTreeMap<String, Tensor>,
    /// `schema`, `key_id`, `recording_id`, `recording_sha256`.
    pub metadata: BTreeMap<String, String>,
}

impl BankFile {
    /// The file's bytes. Tensor order and offsets are the crate's (sorted by dtype, then name);
    /// the metadata map is serialised from a hash map, so equal files can differ in bytes: pin
    /// the exported artifact, never re-serialise to compare.
    ///
    /// # Errors
    ///
    /// [`BankError::Format`] when `safetensors` rejects the table.
    pub fn to_bytes(&self) -> Result<Vec<u8>, BankError> {
        let payloads: Vec<(&String, Dtype, &Vec<usize>, Vec<u8>)> = self
            .tensors
            .iter()
            .map(|(name, t)| (name, t.data.dtype(), &t.shape, t.data.to_le_bytes()))
            .collect();
        let views = payloads
            .iter()
            .map(|(name, dtype, shape, bytes)| {
                TensorView::new(*dtype, (*shape).clone(), bytes).map(|v| ((*name).clone(), v))
            })
            .collect::<Result<Vec<_>, _>>()?;
        let metadata: HashMap<String, String> = self.metadata.clone().into_iter().collect();
        Ok(safetensors::serialize(views, Some(metadata))?)
    }

    /// Parses a file written by this code or by `scripts/bench/speaker_bank/store.py`.
    ///
    /// # Errors
    ///
    /// [`BankError::Format`] for a malformed header or offsets; [`BankError::Invalid`] for a
    /// dtype the bank does not store.
    pub fn from_bytes(bytes: &[u8]) -> Result<Self, BankError> {
        let (_, header) = SafeTensors::read_metadata(bytes)?;
        let metadata = header
            .metadata()
            .clone()
            .unwrap_or_default()
            .into_iter()
            .collect();
        let mut tensors = BTreeMap::new();
        for (name, view) in SafeTensors::deserialize(bytes)?.tensors() {
            let data = TensorData::from_le_bytes(view.dtype(), view.data())?;
            tensors.insert(name, Tensor::new(view.shape().to_vec(), data)?);
        }
        Ok(Self { tensors, metadata })
    }
}

/// Canonical JSON: sorted keys, compact.
///
/// # Errors
///
/// [`BankError::Json`] if the value cannot be serialised.
pub fn canonical_json(value: &Value) -> Result<String, BankError> {
    Ok(serde_json::to_string(value)?)
}

/// sha256 of `bytes`, lower-case hex.
#[must_use]
pub fn sha256_hex(bytes: &[u8]) -> String {
    base16ct::lower::encode_string(&Sha256::digest(bytes))
}

/// The key id of an identity block: first 16 hex of the sha256 of its canonical JSON.
///
/// # Errors
///
/// [`BankError::Json`] if the identity cannot be serialised.
pub fn key_id(identity: &Value) -> Result<String, BankError> {
    Ok(sha256_hex(canonical_json(identity)?.as_bytes())[..16].to_owned())
}

/// The released `chunk` policy of version 1, before the runtime choices are added. Must stay
/// byte-identical to `POLICIES[1]["chunk"]` in `scripts/bench/speaker_bank/keys.py`; the integration
/// test pins its digest.
#[must_use]
pub fn chunk_policy_v1() -> Value {
    json!({
        "policy_version": POLICY_VERSION,
        "sample_rate_hz": 16000,
        "window_s": 10.0,
        "overlap": "as_produced",
        "pooling": "none",
        "dtype": "float32",
    })
}

/// The released `speaker_embed` policy of version 1 (the engine's `Embed` over the windows the
/// app selects), before the runtime choices are added. Must stay byte-identical to
/// `POLICIES[1]["speaker_embed"]` in `scripts/bench/speaker_bank/keys.py`; the integration test
/// pins its digest.
#[must_use]
pub fn speaker_embed_policy_v1() -> Value {
    json!({
        "policy_version": POLICY_VERSION,
        "sample_rate_hz": 16000,
        "window_s": 10.0,
        "window_rule": "tile_to_10s",
        "repeat_fill_below_window": true,
        "max_tiles": 60,
        "select": "top5_longest_merged",
        "min_window_s": 0.5,
        "overlap": "segmentation_as_given",
        "pooling": "mean_of_unit_window_vectors_then_l2",
        "dtype": "float32",
    })
}

/// A complete `KEY.json` for a `chunk` key: identity (hashed), stages and provenance (not).
///
/// # Errors
///
/// [`BankError::Json`] if the identity cannot be serialised.
pub fn key_document(
    identity: Value,
    stages_available: &[&str],
    provenance: Value,
) -> Result<Value, BankError> {
    let mut stages: Vec<&str> = stages_available.to_vec();
    stages.sort_unstable();
    Ok(json!({
        "schema": KEY_SCHEMA,
        "key_id": key_id(&identity)?,
        "identity": identity,
        "stages_available": stages,
        "provenance": provenance,
    }))
}

/// One compact, key-sorted JSON object per line.
///
/// # Errors
///
/// [`BankError::Json`] if a row cannot be serialised.
pub fn rows_jsonl(rows: &[Value]) -> Result<Vec<u8>, BankError> {
    let mut out = Vec::new();
    for row in rows {
        out.extend_from_slice(canonical_json(row)?.as_bytes());
        out.push(b'\n');
    }
    Ok(out)
}

/// Parses a rows file.
///
/// # Errors
///
/// [`BankError::Json`] for a line that is not JSON.
pub fn parse_jsonl(bytes: &[u8]) -> Result<Vec<Value>, BankError> {
    String::from_utf8_lossy(bytes)
        .lines()
        .filter(|l| !l.trim().is_empty())
        .map(|l| Ok(serde_json::from_str(l)?))
        .collect()
}

/// Checks rows against their file (plan A.4.2): `row` indexes `primary` (the kind's first
/// tensor) within range and uniquely, and a `turn`/`speaker` file has one row per vector.
///
/// # Errors
///
/// [`BankError::Invalid`] naming the first row that breaks a rule.
pub fn validate_rows(
    rows: &[Value],
    file: &BankFile,
    primary: &str,
    one_row_per_vector: bool,
) -> Result<(), BankError> {
    let count = file
        .tensors
        .get(primary)
        .and_then(|t| t.shape.first().copied())
        .ok_or_else(|| BankError::Invalid(format!("tensor {primary:?} is missing")))?;
    let mut seen = vec![false; count];
    for (i, row) in rows.iter().enumerate() {
        let index = row
            .get("row")
            .and_then(Value::as_u64)
            .and_then(|v| usize::try_from(v).ok())
            .filter(|v| *v < count)
            .ok_or_else(|| {
                BankError::Invalid(format!(
                    "rows[{i}]: row is outside tensor {primary:?} of {count} rows"
                ))
            })?;
        if std::mem::replace(&mut seen[index], true) {
            return Err(BankError::Invalid(format!(
                "rows[{i}]: duplicate row index {index}"
            )));
        }
    }
    if one_row_per_vector && rows.len() != count {
        return Err(BankError::Invalid(format!(
            "{} rows for {count} vectors: every vector needs one row",
            rows.len()
        )));
    }
    Ok(())
}

/// Writes `bytes` to a new `path`; never replaces. The bytes go to a sibling temporary file
/// and are published with a hard link, which fails when `path` exists.
///
/// # Errors
///
/// [`BankError::Exists`] when `path` exists; [`BankError::Io`] otherwise.
pub fn write_new(path: &Path, bytes: &[u8]) -> Result<(), BankError> {
    let io = |source: std::io::Error| BankError::Io {
        path: path.display().to_string(),
        source,
    };
    if path.exists() {
        return Err(BankError::Exists(path.display().to_string()));
    }
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(io)?;
    }
    let tmp = path.with_extension(format!("tmp{}", std::process::id()));
    let mut file = fs::File::create_new(&tmp).map_err(io)?;
    let written = file.write_all(bytes).and_then(|()| file.sync_all());
    drop(file);
    let linked = written.and_then(|()| fs::hard_link(&tmp, path));
    let _ = fs::remove_file(&tmp);
    linked.map_err(|e| {
        if e.kind() == std::io::ErrorKind::AlreadyExists {
            BankError::Exists(path.display().to_string())
        } else {
            io(e)
        }
    })
}
