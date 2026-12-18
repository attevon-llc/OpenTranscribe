//! Tokenize JSONL documents and print the token table as JSONL, in the oracle's full format.
//!
//!     cargo run --release -p ot-spacy --example spacy_tokens -- PACKAGE INPUTS.jsonl > OUT.jsonl
//!
//! `PACKAGE` is the en_core_web_sm 3.8.0 directory or wheel; `INPUTS.jsonl` has one
//! `{"id", "text"}` per line (`-` reads stdin). The output is a header line with the column
//! names, then `{"id", "text", "tokens"}` per document with the columns of
//! `scripts/bench/spacy_oracle/dump_tokens.py` (`COLUMNS`), so `scripts/bench/model_parity` can compare
//! the two sides line by line.

use std::io::{BufRead as _, BufWriter, Write as _};
use std::path::PathBuf;

use ot_spacy::oracle::{COLUMNS, token_row};
use ot_spacy::{Package, Tokenizer};
use serde_json::{Value, json};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args().skip(1);
    let (Some(package), Some(inputs)) = (args.next(), args.next()) else {
        return Err("usage: spacy_tokens PACKAGE INPUTS.jsonl".into());
    };
    let tokenizer = Tokenizer::from_package(&Package::open(&PathBuf::from(package))?)?;
    let reader: Box<dyn std::io::BufRead> = if inputs == "-" {
        Box::new(std::io::stdin().lock())
    } else {
        Box::new(std::io::BufReader::new(std::fs::File::open(&inputs)?))
    };
    let mut out = BufWriter::new(std::io::stdout().lock());
    writeln!(out, "{}", json!({ "columns": COLUMNS, "side": "rust" }))?;
    for line in reader.lines() {
        let line = line?;
        if line.trim().is_empty() {
            continue;
        }
        let doc_in: Value = serde_json::from_str(&line)?;
        let text = doc_in["text"].as_str().ok_or("missing text")?;
        let doc = tokenizer.tokenize(text)?;
        let tokens: Vec<Value> = doc.tokens.iter().map(token_row).collect();
        writeln!(
            out,
            "{}",
            json!({ "id": doc_in["id"], "text": text, "tokens": tokens })
        )?;
    }
    out.flush()?;
    Ok(())
}
