//! The speaker bank's file format, read and written from Rust against what Python wrote.
//!
//! `backend/tests/fixtures/speaker_bank/py_written.*` is written by `scripts/bench/speaker_bank/store.py`
//! (six real ES2004a reference turns as rows; integer-valued placeholder vectors, because the
//! round trip tests the container and not a model). `rust_written.safetensors` is written by
//! `scripts/engine/fixtures/write_bank_rust_fixture.sh` and read back by `backend/tests/unit/tooling/test_speaker_bank_rust_format.py`.
//! Logical content: `vectors[i][j] = i * 256 + j` (f32, 6x256), `window_count = 1..=6` (u16),
//! `quality = i / 4` (f32).

#![expect(
    clippy::unwrap_used,
    reason = "a failed unwrap in a test is a failed test"
)]

use std::collections::BTreeMap;
use std::path::PathBuf;

use ot_engine_diar::bank::{
    BankError, BankFile, Tensor, TensorData, canonical_json, chunk_policy_v1, key_id, parse_jsonl,
    rows_jsonl, sha256_hex, speaker_embed_policy_v1, validate_rows, write_new,
};
use serde_json::{Value, json};

fn fixtures() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../backend/tests/fixtures/speaker_bank")
}

fn logical_file(metadata: BTreeMap<String, String>) -> BankFile {
    let vectors: Vec<f32> = (0..6 * 256).map(|i| i as f32).collect();
    let quality: Vec<f32> = (0..6).map(|i| i as f32 * 0.25).collect();
    let mut tensors = BTreeMap::new();
    tensors.insert(
        "vectors".to_owned(),
        Tensor::new(vec![6, 256], TensorData::F32(vectors)).unwrap(),
    );
    tensors.insert(
        "window_count".to_owned(),
        Tensor::new(vec![6], TensorData::U16(vec![1, 2, 3, 4, 5, 6])).unwrap(),
    );
    tensors.insert(
        "quality".to_owned(),
        Tensor::new(vec![6], TensorData::F32(quality)).unwrap(),
    );
    BankFile { tensors, metadata }
}

fn py_metadata() -> BTreeMap<String, String> {
    let key: Value =
        serde_json::from_slice(&std::fs::read(fixtures().join("py_written.KEY.json")).unwrap())
            .unwrap();
    BTreeMap::from([
        ("schema".to_owned(), "ot-speaker-bank-rows/v1".to_owned()),
        (
            "key_id".to_owned(),
            key["key_id"].as_str().unwrap().to_owned(),
        ),
        ("recording_id".to_owned(), "ES2004a".to_owned()),
        ("recording_sha256".to_owned(), "f".repeat(64)),
    ])
}

#[test]
fn rust_reads_the_file_python_wrote_bit_equal() {
    let bytes = std::fs::read(fixtures().join("py_written.safetensors")).unwrap();
    let file = BankFile::from_bytes(&bytes).unwrap();
    assert_eq!(file, logical_file(py_metadata()));
}

#[test]
fn the_rows_python_wrote_validate_against_the_tensors() {
    let rows =
        parse_jsonl(&std::fs::read(fixtures().join("py_written.rows.jsonl")).unwrap()).unwrap();
    let file =
        BankFile::from_bytes(&std::fs::read(fixtures().join("py_written.safetensors")).unwrap())
            .unwrap();
    validate_rows(&rows, &file, "vectors", true).unwrap();
    assert_eq!(rows.len(), 6);
    assert!(
        rows[0]["participant_id"]
            .as_str()
            .unwrap()
            .starts_with("ami:")
    );
}

#[test]
fn a_row_beyond_the_tensor_or_a_duplicate_is_rejected() {
    let file = logical_file(BTreeMap::new());
    let beyond = [json!({"row": 6})];
    assert!(matches!(
        validate_rows(&beyond, &file, "vectors", false),
        Err(BankError::Invalid(m)) if m.contains("outside")
    ));
    let twice = [json!({"row": 1}), json!({"row": 1})];
    assert!(matches!(
        validate_rows(&twice, &file, "vectors", false),
        Err(BankError::Invalid(m)) if m.contains("duplicate")
    ));
    let short = [json!({"row": 0})];
    assert!(matches!(
        validate_rows(&short, &file, "vectors", true),
        Err(BankError::Invalid(m)) if m.contains("every vector")
    ));
}

#[test]
fn what_rust_writes_rust_reads_back_equal() {
    let file = logical_file(py_metadata());
    let again = BankFile::from_bytes(&file.to_bytes().unwrap()).unwrap();
    assert_eq!(again, file);
}

/// With `OT_BANK_FIXTURE_WRITE=1` the fixture is written first
/// (`scripts/engine/fixtures/write_bank_rust_fixture.sh`, when the container format changes).
#[test]
fn the_rust_written_fixture_holds_the_logical_content() {
    let path = fixtures().join("rust_written.safetensors");
    if std::env::var_os("OT_BANK_FIXTURE_WRITE").is_some_and(|v| v == "1") {
        let bytes = logical_file(py_metadata()).to_bytes().unwrap();
        std::fs::write(&path, bytes).unwrap();
    }
    let bytes = std::fs::read(path).unwrap();
    assert_eq!(
        BankFile::from_bytes(&bytes).unwrap(),
        logical_file(py_metadata())
    );
}

#[test]
fn write_new_never_replaces_a_file() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("sets/abc/ami/ES2004a.rows.jsonl");
    write_new(&path, b"one\n").unwrap();
    assert!(matches!(
        write_new(&path, b"two\n"),
        Err(BankError::Exists(_))
    ));
    assert_eq!(std::fs::read(&path).unwrap(), b"one\n");
    let leftovers: Vec<_> = std::fs::read_dir(path.parent().unwrap())
        .unwrap()
        .map(|e| e.unwrap().file_name())
        .collect();
    assert_eq!(leftovers.len(), 1, "no temporary file stays: {leftovers:?}");
}

#[test]
fn rows_are_canonical_one_object_per_line() {
    let bytes = rows_jsonl(&[json!({"row": 0, "b": 1, "a": "x"})]).unwrap();
    assert_eq!(bytes, b"{\"a\":\"x\",\"b\":1,\"row\":0}\n");
}

/// The Python side pins the same digest (`PINNED_POLICY_DIGESTS[1]["chunk"]` in
/// `test_speaker_bank_keys.py`): the two languages describe one policy.
#[test]
fn the_released_chunk_policy_matches_the_python_pin() {
    let digest = sha256_hex(canonical_json(&chunk_policy_v1()).unwrap().as_bytes());
    assert_eq!(
        digest,
        "5c9dcc225bfc665028125734b4077a34676e5168dd2e5572fe65acf17573ebf3"
    );
}

/// The same for `PINNED_POLICY_DIGESTS[1]["speaker_embed"]`: the `rust-embed` keys the example
/// `diar_bank embed` writes are the keys the Python producer writes.
#[test]
fn the_released_speaker_embed_policy_matches_the_python_pin() {
    let digest = sha256_hex(
        canonical_json(&speaker_embed_policy_v1())
            .unwrap()
            .as_bytes(),
    );
    assert_eq!(
        digest,
        "fd7a2378e44f61220e8f02743ef238cab0406d81494842ec0a9d8dd7e1e0f7a7"
    );
}

#[test]
fn the_key_id_of_the_python_key_document_is_reproduced() {
    let doc: Value =
        serde_json::from_slice(&std::fs::read(fixtures().join("py_written.KEY.json")).unwrap())
            .unwrap();
    assert_eq!(
        key_id(&doc["identity"]).unwrap(),
        doc["key_id"].as_str().unwrap()
    );
}
