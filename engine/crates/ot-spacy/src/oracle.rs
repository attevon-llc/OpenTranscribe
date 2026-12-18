//! The token-table format of `scripts/bench/spacy_oracle/dump_tokens.py` (full mode) and the
//! document format of `scripts/bench/spacy_oracle/dump_pipeline.py`, so the Rust side
//! (`examples/spacy_tokens.rs`, `examples/spacy_pipeline.rs`, the parity tests) writes exactly
//! what the oracle writes and the two compare line by line.

use serde_json::{Value, json};

use crate::annotation::Annotation;
use crate::language::Document;
use crate::tokenizer::Token;

/// `dump_tokens.py COLUMNS`: offsets and flags, then the attribute ids, then their strings.
pub const COLUMNS: [&str; 18] = [
    "idx", "len", "spacy", "orth", "lower", "norm", "prefix", "suffix", "shape", "is_space",
    "is_punct", "is_stop", "like_num", "lower_", "norm_", "prefix_", "suffix_", "shape_",
];

/// One token as a row of [`COLUMNS`].
pub fn token_row(t: &Token) -> Value {
    json!([
        t.idx,
        t.text().chars().count(),
        u8::from(t.spacy),
        t.lex.orth.id,
        t.lex.lower.id,
        t.norm(),
        t.lex.prefix.id,
        t.lex.suffix.id,
        t.lex.shape.id,
        u8::from(t.lex.is_space),
        u8::from(t.lex.is_punct),
        u8::from(t.lex.is_stop),
        u8::from(t.lex.like_num),
        t.lex.lower.text,
        t.norm_text(),
        t.lex.prefix.text,
        t.lex.suffix.text,
        t.lex.shape.text,
    ])
}

/// `dump_pipeline.py COLUMNS`: per token, what the whole pipeline sets and Presidio reads.
pub const PIPELINE_COLUMNS: [&str; 13] = [
    "idx",
    "len",
    "spacy",
    "tag",
    "pos",
    "morph",
    "has_morph",
    "lemma",
    "head",
    "dep",
    "sent_start",
    "is_stop",
    "is_punct",
];

/// One token of a processed document as a row of [`PIPELINE_COLUMNS`].
pub fn pipeline_token_row(t: &Token, a: &Annotation) -> Value {
    json!([
        t.idx,
        t.text().chars().count(),
        u8::from(t.spacy),
        a.tag,
        a.pos,
        a.morph_str(),
        a.morph.is_some(),
        a.lemma_str(),
        a.head,
        a.dep,
        a.sent_start,
        t.lex.is_stop,
        t.lex.is_punct,
    ])
}

/// A processed document as `dump_pipeline.py` writes it: `{id, text, nn, tokens, ents}`.
pub fn pipeline_row(id: &str, doc: &Document) -> Value {
    let tokens: Vec<Value> = doc
        .doc
        .tokens
        .iter()
        .zip(&doc.annotations)
        .map(|(t, a)| pipeline_token_row(t, a))
        .collect();
    let ents: Vec<Value> = doc
        .ents
        .iter()
        .map(|e| json!([e.start, e.end, e.label, e.start_char, e.end_char]))
        .collect();
    json!({
        "id": id,
        "text": doc.doc.text,
        "nn": {
            "tags": doc.model_output.tags,
            "heads": doc.model_output.heads,
            "deps": doc.model_output.deps,
        },
        "tokens": tokens,
        "ents": ents,
    })
}
