//! The token-table format of `scripts/spacy_oracle/dump_tokens.py` (full mode), so the Rust
//! side (`examples/spacy_tokens.rs`, `tests/parity_sets.rs`) writes exactly what the oracle
//! writes and the two compare line by line.

use serde_json::{Value, json};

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
