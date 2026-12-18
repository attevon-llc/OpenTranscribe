//! Run the whole en_core_web_sm pipeline over JSONL documents, print the documents in the format
//! of `scripts/bench/spacy_oracle/dump_pipeline.py`, and report throughput on stderr.
//!
//!     cargo run --release -p ot-spacy --example spacy_pipeline -- \
//!         PACKAGE INPUTS.jsonl [--threads N] > OUT.jsonl
//!
//! `PACKAGE` is the en_core_web_sm 3.8.0 directory or the pinned wheel; `INPUTS.jsonl` has one
//! `{"id", "text"}` per line (a `dump_pipeline.py` output works too: its header line has no
//! text and is skipped). `--threads` (default 4) spreads documents over threads with
//! `Language::pipe`; the output does not depend on it. stderr gets one line: documents, tokens,
//! threads, wall seconds (load excluded), microseconds per token and documents per second.

use std::io::{BufWriter, Write as _};
use std::path::PathBuf;
use std::time::Instant;

use ot_spacy::Language;
use ot_spacy::oracle::{PIPELINE_COLUMNS, pipeline_row};
use serde_json::{Value, json};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let (Some(package), Some(inputs)) = (args.first(), args.get(1)) else {
        return Err("usage: spacy_pipeline PACKAGE INPUTS.jsonl [--threads N]".into());
    };
    let threads = match args.get(2).map(String::as_str) {
        Some("--threads") => args.get(3).ok_or("--threads needs a value")?.parse()?,
        Some(other) => return Err(format!("unknown argument {other}").into()),
        None => 4,
    };
    let language = Language::load(&PathBuf::from(package))?;
    let mut docs: Vec<(Value, String)> = Vec::new();
    for line in std::fs::read_to_string(inputs)?.lines() {
        if line.trim().is_empty() {
            continue;
        }
        let row: Value = serde_json::from_str(line)?;
        if let Some(text) = row["text"].as_str() {
            docs.push((row["id"].clone(), text.to_owned()));
        }
    }
    let texts: Vec<&str> = docs.iter().map(|(_, t)| t.as_str()).collect();
    let started = Instant::now();
    let results = language.pipe(&texts, threads);
    let seconds = started.elapsed().as_secs_f64();
    let mut out = BufWriter::new(std::io::stdout().lock());
    writeln!(
        out,
        "{}",
        json!({ "columns": PIPELINE_COLUMNS, "side": "rust" })
    )?;
    let mut tokens = 0usize;
    for ((id, _), result) in docs.iter().zip(results) {
        let doc = result?;
        tokens += doc.doc.tokens.len();
        writeln!(
            out,
            "{}",
            pipeline_row(id.as_str().unwrap_or_default(), &doc)
        )?;
    }
    out.flush()?;
    eprintln!(
        "{} documents, {tokens} tokens, {threads} threads, {seconds:.2} s, {:.1} us/token, \
         {:.1} docs/s",
        docs.len(),
        seconds * 1e6 / tokens.max(1) as f64,
        docs.len() as f64 / seconds
    );
    Ok(())
}
