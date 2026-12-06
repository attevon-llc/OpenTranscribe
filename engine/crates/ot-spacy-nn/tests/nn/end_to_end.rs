//! The whole model half on the goldens: identical tags, heads, labels, sentence starts and
//! entities, and the identical move at every parser and NER step. Prints the smallest decision
//! margin (best valid score minus the runner-up) and where it occurred.

use ot_spacy_nn::NnPipeline;
use ot_spacy_nn::pipeline::Trace;

use crate::common::{Set, TestResult, goldens, package_dir};

fn annotations_and_moves(set: Set) -> TestResult {
    let pipeline = NnPipeline::load_dir(&package_dir()?)?;
    let mut smallest: Option<(f32, String)> = None;
    for doc in goldens(set)? {
        let mut trace = Trace::default();
        let out = pipeline.run_traced(&doc.features(), Some(&mut trace));
        let id = &doc.id;
        assert_eq!(out.tags, doc.tags, "{id}: tags");
        let parser: Vec<Option<usize>> = trace.parser.iter().map(|s| s.action).collect();
        let want: Vec<Option<usize>> = doc.parser_steps.iter().map(|s| Some(s.action)).collect();
        assert_eq!(parser, want, "{id}: parser moves");
        assert_eq!(out.heads, doc.heads, "{id}: heads");
        assert_eq!(out.deps, doc.deps, "{id}: deps");
        assert_eq!(out.sent_starts, doc.sent_starts, "{id}: sentence starts");
        let ner: Vec<Option<usize>> = trace.ner.iter().map(|s| s.action).collect();
        let want: Vec<Option<usize>> = doc.ner_steps.iter().map(|s| Some(s.action)).collect();
        assert_eq!(ner, want, "{id}: NER moves");
        let ents: Vec<(usize, usize, String)> = out
            .ents
            .iter()
            .map(|e| (e.start, e.end, e.label.clone()))
            .collect();
        assert_eq!(ents, doc.ents, "{id}: entities");
        for (kind, steps) in [("parser", &trace.parser), ("ner", &trace.ner)] {
            for (i, step) in steps.iter().enumerate() {
                if let Some(m) = step.margin()
                    && smallest.as_ref().is_none_or(|(s, _)| m < *s)
                {
                    smallest = Some((m, format!("{id} {kind} step {i}")));
                }
            }
        }
    }
    if let Some((margin, at)) = smallest {
        println!("smallest decision margin {margin:.6e} at {at}");
    }
    Ok(())
}

#[test]
#[ignore = "needs OT_SPACY_PACKAGE_DIR (the model weights are not committed)"]
fn annotations_and_moves_match_spacy() -> TestResult {
    annotations_and_moves(Set::InHouse)
}

#[test]
#[ignore = "needs OT_SPACY_PACKAGE_DIR and the Earnings-21 goldens outside git"]
fn annotations_and_moves_match_spacy_on_earnings21() -> TestResult {
    annotations_and_moves(Set::Earnings21)
}
