//! The tokenizer an export carries: [`TOKENIZER_FILE`] beside the weights, which the runtime's
//! text side loads with the `tokenizers` crate.
//!
//! A snapshot that publishes `tokenizer.json` (OpenAI's and distil-whisper's checkpoints) has it
//! copied byte for byte. A fine-tune that ships only the slow tokenizer's files (CrisperWhisper:
//! `vocab.json`, `merges.txt` and `tokenizer_config.json`) gets one written from them the way
//! `transformers`' `WhisperConverter` (`convert_slow_tokenizer.py`) builds the fast tokenizer: a
//! byte-level BPE without a prefix space, dropout or unknown token, the byte-level decoder, and
//! every entry of `tokenizer_config.json`'s `added_tokens_decoder` as an added token with its own
//! id and flags. The post-processor that converter adds is left out: the runtime encodes without
//! special tokens and builds its prompts from the manifest's ids.
//!
//! The ids are the point. `tokenizers` 0.23.2 gives an added token the id its model has for the
//! same string, else the next free id after the vocabulary (`AddedVocabulary::add_tokens`, also on
//! load: `TokenizerImpl`'s deserializer only warns when the declared id differs), so a vocabulary
//! with holes (CrisperWhisper removed 5,192 BPE tokens and kept the ids of the rest) would
//! renumber `<|endoftext|>`'s neighbours and every token after them. So each added token is also
//! an entry of the BPE vocabulary at its declared id. Where the slow tokenizer declared an added
//! token at the id of a BPE token (CrisperWhisper's `[v_sp_1]` at the id of `кого`), both strings
//! name that id: encoding the BPE string still gives it, decoding it gives the added token, as the
//! slow tokenizer's `added_tokens_decoder` takes precedence over its `encoder`. `Tokenizer::save`
//! keeps one string per id, so the file is written as JSON here and then loaded back with the
//! crate and checked, every added token at its declared id, before the export uses it.
//! Docs: <https://docs.rs/tokenizers/0.23.2/tokenizers/tokenizer/struct.Tokenizer.html>
//! (`from_bytes`, `token_to_id`, `decode`), `models::bpe::BPE` (vocab and merges).

use std::collections::BTreeMap;
use std::path::Path;

use serde::Deserialize;
use serde_json::{Value, json};

use super::ExportError;
use super::snapshot::read_json;

/// The tokenizer file of a snapshot and of an export.
pub const TOKENIZER_FILE: &str = "tokenizer.json";

/// The tokenizer of a snapshot: the bytes an export writes and its added tokens.
#[derive(Debug)]
pub struct SnapshotTokenizer {
    /// `tokenizer.json` as the export writes it.
    pub json: Vec<u8>,
    /// `content -> id` of every added token.
    pub added: BTreeMap<String, u32>,
}

#[derive(Debug, Deserialize)]
struct FastTokenizer {
    #[serde(default)]
    added_tokens: Vec<FastAdded>,
}

#[derive(Debug, Deserialize)]
struct FastAdded {
    id: u32,
    content: String,
}

/// `tokenizer_config.json`, the part the conversion reads.
#[derive(Debug, Deserialize)]
struct SlowConfig {
    #[serde(default)]
    add_prefix_space: bool,
    #[serde(default)]
    added_tokens_decoder: BTreeMap<String, SlowAdded>,
}

/// One entry of `added_tokens_decoder` (`AddedToken.__getstate__` in `tokenizers`).
#[derive(Debug, Deserialize)]
struct SlowAdded {
    content: String,
    #[serde(default)]
    single_word: bool,
    #[serde(default)]
    lstrip: bool,
    #[serde(default)]
    rstrip: bool,
    #[serde(default = "yes")]
    normalized: bool,
    #[serde(default)]
    special: bool,
}

fn yes() -> bool {
    true
}

/// The snapshot's own `tokenizer.json`, or one built from its slow tokenizer's files.
///
/// # Errors
///
/// [`ExportError`] naming the file that is missing or malformed, or the added token the built
/// tokenizer does not give its declared id.
pub fn snapshot_tokenizer(dir: &Path) -> Result<SnapshotTokenizer, ExportError> {
    let fast = dir.join(TOKENIZER_FILE);
    if fast.exists() {
        let parsed: FastTokenizer = read_json(&fast)?;
        let json = std::fs::read(&fast).map_err(|source| ExportError::Io { path: fast, source })?;
        let added = parsed
            .added_tokens
            .into_iter()
            .map(|t| (t.content, t.id))
            .collect();
        return Ok(SnapshotTokenizer { json, added });
    }
    from_slow_files(dir)
}

/// `tokenizer.json` written from `vocab.json`, `merges.txt` and `tokenizer_config.json`.
fn from_slow_files(dir: &Path) -> Result<SnapshotTokenizer, ExportError> {
    let config_path = dir.join("tokenizer_config.json");
    let config: SlowConfig = read_json(&config_path)?;
    if config.added_tokens_decoder.is_empty() {
        return Err(ExportError::Invalid(format!(
            "{}: no {TOKENIZER_FILE} and no added_tokens_decoder to build one from",
            config_path.display()
        )));
    }
    let mut vocab: BTreeMap<String, u32> = read_json(&dir.join("vocab.json"))?;
    let merges = read_merges(&dir.join("merges.txt"))?;
    let mut added_tokens = Vec::with_capacity(config.added_tokens_decoder.len());
    let mut added = BTreeMap::new();
    for (key, token) in config.added_tokens_decoder {
        let id: u32 = key.parse().map_err(|_| {
            ExportError::Invalid(format!(
                "{}: added token id {key:?} is not a number",
                config_path.display()
            ))
        })?;
        vocab.insert(token.content.clone(), id);
        added.insert(token.content.clone(), id);
        added_tokens.push(json!({
            "id": id,
            "content": token.content,
            "single_word": token.single_word,
            "lstrip": token.lstrip,
            "rstrip": token.rstrip,
            "normalized": token.normalized,
            "special": token.special,
        }));
    }
    added_tokens.sort_by_key(|t| t["id"].as_u64());
    let byte_level = |add_prefix_space: bool| {
        json!({
            "type": "ByteLevel",
            "add_prefix_space": add_prefix_space,
            "trim_offsets": true,
            "use_regex": true,
        })
    };
    let document = json!({
        "version": "1.0",
        "truncation": Value::Null,
        "padding": Value::Null,
        "added_tokens": added_tokens,
        "normalizer": Value::Null,
        "pre_tokenizer": byte_level(config.add_prefix_space),
        "post_processor": Value::Null,
        "decoder": byte_level(true),
        "model": {
            "type": "BPE",
            "dropout": Value::Null,
            "unk_token": Value::Null,
            "continuing_subword_prefix": "",
            "end_of_word_suffix": "",
            "fuse_unk": false,
            "byte_fallback": false,
            "ignore_merges": false,
            "vocab": vocab,
            "merges": merges,
        },
    });
    let mut json = serde_json::to_vec_pretty(&document).map_err(|source| ExportError::Json {
        path: dir.join(TOKENIZER_FILE),
        source,
    })?;
    json.push(b'\n');
    check_ids(&json, &added)?;
    Ok(SnapshotTokenizer { json, added })
}

/// `merges.txt`: one `a b` pair per line after the `#version` header.
fn read_merges(path: &Path) -> Result<Vec<[String; 2]>, ExportError> {
    let text = std::fs::read_to_string(path).map_err(|source| ExportError::Io {
        path: path.to_path_buf(),
        source,
    })?;
    text.lines()
        .filter(|line| !line.is_empty() && !line.starts_with("#version"))
        .map(|line| match line.split(' ').collect::<Vec<_>>()[..] {
            [a, b] => Ok([a.to_owned(), b.to_owned()]),
            _ => Err(ExportError::Invalid(format!(
                "{}: {line:?} is not a pair",
                path.display()
            ))),
        })
        .collect()
}

/// Loads `json` with the `tokenizers` crate and checks that every added token encodes to its
/// declared id and that id decodes back to it.
fn check_ids(json: &[u8], added: &BTreeMap<String, u32>) -> Result<(), ExportError> {
    let tokenizer = tokenizers::Tokenizer::from_bytes(json)
        .map_err(|e| ExportError::Invalid(format!("the built {TOKENIZER_FILE}: {e}")))?;
    for (content, id) in added {
        let decoded = tokenizer
            .decode(&[*id], false)
            .map_err(|e| ExportError::Invalid(format!("the built {TOKENIZER_FILE}: {e}")))?;
        if tokenizer.token_to_id(content) != Some(*id) || decoded != *content {
            return Err(ExportError::Invalid(format!(
                "the built {TOKENIZER_FILE} does not give {content:?} its id {id}"
            )));
        }
    }
    Ok(())
}
