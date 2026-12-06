//! Runs `ot-spacy-nn` over oracle dumps of `scripts/spacy_oracle/dump_nn.py` (any `--detail`)
//! and reports parity, speed and the decision-margin report of plan section 4.3.
//!
//! ```text
//! cargo run --release -p ot-spacy-nn --example spacy_nn_bench -- \
//!     <en_core_web_sm-3.8.0 dir> <dump dir> [--margin-below 1e-4]
//! ```
//!
//! Prints, per document that differs, the first differing field; then the totals (documents,
//! tokens, documents identical in tags / heads / labels / sentence starts / entities and in
//! every move), the time per token and documents per second on one thread, the smallest decision
//! margin (best valid score minus the runner-up) with its document and step, and every step
//! whose margin is below the threshold. Exits 1 when any document differs.

use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Instant;

use ot_spacy_nn::pipeline::Trace;
use ot_spacy_nn::{NnPipeline, TokenFeatures};
use serde::Deserialize;

#[derive(Deserialize)]
struct Step {
    action: usize,
}

#[derive(Deserialize)]
struct Dump {
    id: String,
    attrs: std::collections::BTreeMap<String, Vec<u64>>,
    tags: Vec<String>,
    heads: Vec<usize>,
    deps: Vec<String>,
    sent_starts: Vec<i8>,
    parser_steps: Vec<Step>,
    ner_steps: Vec<Step>,
    ents: Vec<(usize, usize, String)>,
}

impl Dump {
    fn features(&self) -> Vec<TokenFeatures> {
        let col = |name: &str| self.attrs.get(name).cloned().unwrap_or_default();
        let (norm, prefix, suffix, shape, spacy, space) = (
            col("NORM"),
            col("PREFIX"),
            col("SUFFIX"),
            col("SHAPE"),
            col("SPACY"),
            col("IS_SPACE"),
        );
        (0..norm.len())
            .map(|i| TokenFeatures {
                norm: norm[i],
                prefix: prefix[i],
                suffix: suffix[i],
                shape: shape[i],
                spacy: spacy[i] != 0,
                is_space: space[i] != 0,
            })
            .collect()
    }
}

fn dumps(dir: &Path) -> Result<Vec<PathBuf>, String> {
    let mut paths: Vec<PathBuf> = std::fs::read_dir(dir)
        .map_err(|e| format!("{}: {e}", dir.display()))?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| {
            p.extension().is_some_and(|x| x == "json")
                && p.file_name().is_some_and(|n| n != "params.sha256.json")
        })
        .collect();
    paths.sort();
    Ok(paths)
}

/// The first field where the run differs from the dump, if any.
fn first_difference(dump: &Dump, trace: &Trace, out: &ot_spacy_nn::NnDoc) -> Option<&'static str> {
    let moves = |steps: &[ot_spacy_nn::greedy::Step]| -> Vec<Option<usize>> {
        steps.iter().map(|s| s.action).collect()
    };
    let want =
        |steps: &[Step]| -> Vec<Option<usize>> { steps.iter().map(|s| Some(s.action)).collect() };
    let ents: Vec<(usize, usize, String)> = out
        .ents
        .iter()
        .map(|e| (e.start, e.end, e.label.clone()))
        .collect();
    [
        (out.tags != dump.tags, "tags"),
        (
            moves(&trace.parser) != want(&dump.parser_steps),
            "parser moves",
        ),
        (out.heads != dump.heads, "heads"),
        (out.deps != dump.deps, "deps"),
        (out.sent_starts != dump.sent_starts, "sentence starts"),
        (moves(&trace.ner) != want(&dump.ner_steps), "NER moves"),
        (ents != dump.ents, "entities"),
    ]
    .into_iter()
    .find_map(|(differs, what)| differs.then_some(what))
}

fn run() -> Result<bool, String> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [package, dump_dir, rest @ ..] = args.as_slice() else {
        return Err("usage: spacy_nn_bench <package dir> <dump dir> [--margin-below X]".into());
    };
    let threshold: f32 = match rest {
        [flag, value] if flag == "--margin-below" => {
            value.parse().map_err(|e| format!("--margin-below: {e}"))?
        }
        [] => 1e-4,
        _ => return Err("unknown arguments".into()),
    };
    let pipeline = NnPipeline::load_dir(Path::new(package)).map_err(|e| e.to_string())?;
    let (mut docs, mut tokens, mut identical) = (0_usize, 0_usize, 0_usize);
    let mut elapsed = 0.0_f64;
    let mut smallest: Option<(f32, String)> = None;
    let mut below: Vec<(f32, String)> = Vec::new();
    for path in dumps(Path::new(dump_dir))? {
        let bytes = std::fs::read(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        let dump: Dump =
            serde_json::from_slice(&bytes).map_err(|e| format!("{}: {e}", path.display()))?;
        let features = dump.features();
        let mut trace = Trace::default();
        let start = Instant::now();
        let out = pipeline.run_traced(&features, Some(&mut trace));
        elapsed += start.elapsed().as_secs_f64();
        docs += 1;
        tokens += features.len();
        match first_difference(&dump, &trace, &out) {
            None => identical += 1,
            Some(what) => println!("{}: {what} differ", dump.id),
        }
        for (kind, steps) in [("parser", &trace.parser), ("ner", &trace.ner)] {
            for (i, step) in steps.iter().enumerate() {
                let Some(m) = step.margin() else { continue };
                let at = format!("{} {kind} step {i}", dump.id);
                if m < threshold {
                    below.push((m, at.clone()));
                }
                if smallest.as_ref().is_none_or(|(s, _)| m < *s) {
                    smallest = Some((m, at));
                }
            }
        }
    }
    println!("documents {docs}, tokens {tokens}, identical {identical}/{docs}");
    if tokens > 0 && elapsed > 0.0 {
        println!(
            "one thread: {:.2} us per token, {:.1} documents per second ({elapsed:.2} s)",
            elapsed * 1e6 / tokens as f64,
            docs as f64 / elapsed
        );
    }
    if let Some((m, at)) = &smallest {
        println!("smallest decision margin {m:.6e} at {at}");
    }
    println!("steps with margin below {threshold:e}: {}", below.len());
    for (m, at) in &below {
        println!("  {m:.6e} {at}");
    }
    Ok(identical == docs)
}

fn main() -> ExitCode {
    match run() {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::FAILURE,
        Err(e) => {
            eprintln!("{e}");
            ExitCode::from(2)
        }
    }
}
