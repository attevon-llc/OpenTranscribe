//! Tokenizer parity against Python's fast tokenizer: ids, attention masks, token types and
//! code point offsets, for single texts and cross-encoder pairs, with truncation and batch
//! padding. Goldens: `tests/fixtures/tokenizer/goldens.json`, written by
//! `scripts/bench/model_parity/oracle_tokenizer.py` from the committed `tokenizer.json`.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::path::{Path, PathBuf};

use ot_engine_text::{Encoded, TextTokenizer, TokenizerOptions};
use serde::Deserialize;

#[derive(Deserialize)]
struct Golden {
    ids: Vec<u32>,
    attention_mask: Vec<u32>,
    type_ids: Vec<u32>,
    offsets: Vec<(usize, usize)>,
}

#[derive(Deserialize)]
struct Single {
    max_length: usize,
    texts: Vec<String>,
    encoded: Vec<Golden>,
}

#[derive(Deserialize)]
struct Pair {
    max_length: usize,
    query: String,
    passages: Vec<String>,
    encoded: Vec<Golden>,
}

#[derive(Deserialize)]
struct Goldens {
    pad_token: String,
    single: Single,
    pair: Pair,
}

fn dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/tokenizer")
}

fn goldens() -> Goldens {
    let text = std::fs::read_to_string(dir().join("goldens.json")).unwrap();
    serde_json::from_str(&text).unwrap()
}

fn tokenizer(max_length: usize, pad_token: &str) -> TextTokenizer {
    TextTokenizer::from_file(
        &dir().join("tokenizer.json"),
        &TokenizerOptions {
            max_length,
            pad_token: pad_token.to_owned(),
        },
    )
    .unwrap()
}

fn assert_same(label: &str, got: &[Encoded], want: &[Golden]) {
    assert_eq!(got.len(), want.len(), "{label}: batch size");
    for (i, (g, w)) in got.iter().zip(want).enumerate() {
        assert_eq!(g.ids, w.ids, "{label}[{i}]: ids");
        assert_eq!(
            g.attention_mask, w.attention_mask,
            "{label}[{i}]: attention mask"
        );
        assert_eq!(g.type_ids, w.type_ids, "{label}[{i}]: token types");
        assert_eq!(g.offsets, w.offsets, "{label}[{i}]: code point offsets");
    }
}

#[test]
fn single_texts_match_python() {
    let g = goldens();
    let tok = tokenizer(g.single.max_length, &g.pad_token);
    let got = tok.encode_batch(&g.single.texts).unwrap();
    assert_same("single", &got, &g.single.encoded);
    // The fixture must exercise truncation, padding and non-ASCII offsets, or the test proves
    // little: one input fills max_length, one is padded, one has a multi-byte character.
    assert!(got.iter().any(|e| e.attention_mask.iter().all(|m| *m == 1)));
    assert!(got.iter().any(|e| e.attention_mask.contains(&0)));
    assert!(g.single.texts.iter().any(|t| t.len() != t.chars().count()));
}

#[test]
fn pairs_match_python() {
    let g = goldens();
    let tok = tokenizer(g.pair.max_length, &g.pad_token);
    let got = tok.encode_pairs(&g.pair.query, &g.pair.passages).unwrap();
    assert_same("pair", &got, &g.pair.encoded);
    assert!(got.iter().any(|e| e.type_ids.contains(&1)));
}

#[test]
fn an_unknown_pad_token_is_an_error() {
    // The fixture carries its own padding entry, so the option is only read without one; a
    // tokenizer.json without padding and an unknown pad token must fail to load.
    let g = goldens();
    let mut json: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(dir().join("tokenizer.json")).unwrap())
            .unwrap();
    json["padding"] = serde_json::Value::Null;
    let tmp = tempfile::tempdir().unwrap();
    let path = tmp.path().join("tokenizer.json");
    std::fs::write(&path, json.to_string()).unwrap();
    let ok = TextTokenizer::from_file(
        &path,
        &TokenizerOptions {
            max_length: 8,
            pad_token: g.pad_token,
        },
    );
    assert!(ok.is_ok());
    let bad = TextTokenizer::from_file(
        &path,
        &TokenizerOptions {
            max_length: 8,
            pad_token: "<nope>".into(),
        },
    );
    assert!(bad.is_err());
}
