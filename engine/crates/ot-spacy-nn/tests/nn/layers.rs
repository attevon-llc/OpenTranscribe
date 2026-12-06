//! Per-layer numerics against thinc on the goldens: both tok2vec chains (embed and every
//! residual block), the tagger logits, the parser's token vectors, and the parser and NER score
//! vectors at every oracle step (the state is advanced with the oracle's own moves, so a wrong
//! decision cannot cascade into the comparison). Bar: rel-L2 at most 1e-6 per document and
//! layer (plan section 4.3); the run also prints the share of bit-identical values.

use std::collections::BTreeMap;

use ndarray::Array2;
use ot_spacy_nn::NnPipeline;
use ot_spacy_nn::greedy::TransitionSystem;
use ot_spacy_nn::parser_model::{ParserModel, Precomputed};
use ot_spacy_nn::state::{State, StateToken};

use crate::common::{GoldenStep, Set, TestResult, agreement, floats, goldens, matrix, package_dir};

const BAR: f64 = 1e-6;

/// Worst rel-L2, identical values and total values per layer.
#[derive(Default)]
struct Table(BTreeMap<String, (f64, usize, usize)>);

impl Table {
    fn compare(&mut self, layer: &str, ours: &[f32], oracle: &[f32]) -> TestResult {
        let a = agreement(ours, oracle)?;
        let row = self.0.entry(layer.to_owned()).or_default();
        row.0 = row.0.max(a.rel_l2);
        row.1 += a.identical;
        row.2 += a.total;
        Ok(())
    }

    fn compare_matrix(&mut self, layer: &str, ours: &Array2<f32>, oracle_b64: &str) -> TestResult {
        let oracle = matrix(oracle_b64, ours.ncols())?;
        if ours.dim() != oracle.dim() {
            return Err(format!("{layer}: shape {:?} != {:?}", ours.dim(), oracle.dim()).into());
        }
        let ours: Vec<f32> = ours.iter().copied().collect();
        let oracle: Vec<f32> = oracle.iter().copied().collect();
        self.compare(layer, &ours, &oracle)
    }

    fn print_and_check(&self) {
        println!(
            "{:<22} {:>12} {:>14}",
            "layer", "max rel-L2", "bit-identical"
        );
        let mut failed = Vec::new();
        for (layer, (rel, same, total)) in &self.0 {
            let share = *same as f64 / (*total).max(1) as f64;
            println!("{layer:<22} {rel:>12.3e} {:>13.4}%", share * 100.0);
            if *rel > BAR {
                failed.push(layer.clone());
            }
        }
        assert!(failed.is_empty(), "layers above rel-L2 {BAR}: {failed:?}");
    }
}

/// One model's step scores along the oracle's own moves.
struct Steps<'a, T> {
    layer: &'a str,
    model: &'a ParserModel,
    pre: &'a Precomputed,
    system: &'a T,
}

impl<T: TransitionSystem> Steps<'_, T> {
    fn compare(
        &self,
        table: &mut Table,
        tokens: &[StateToken],
        steps: &[GoldenStep],
    ) -> TestResult {
        let mut state = State::new(tokens);
        for step in steps {
            let context = state.context_tokens(self.system.n_features());
            let scores = self.model.scores(self.pre, &context);
            table.compare(self.layer, &scores, &floats(&step.scores)?)?;
            self.system.apply(&mut state, step.action);
        }
        Ok(())
    }
}

fn every_layer(set: Set) -> TestResult {
    let pipeline = NnPipeline::load_dir(&package_dir()?)?;
    let (parser, parser_moves) = pipeline.parser();
    let (ner, ner_moves) = pipeline.ner();
    let ner_t2v = ner.tok2vec().ok_or("the NER has no tok2vec")?;
    let mut table = Table::default();
    for doc in goldens(set)? {
        let features = doc.features();
        for (prefix, t2v, oracle) in [
            ("tok2vec", pipeline.tok2vec(), &doc.tok2vec),
            ("ner.tok2vec", ner_t2v, &doc.ner_tok2vec),
        ] {
            let layers = t2v.forward_layers(&features);
            table.compare_matrix(&format!("{prefix}.embed"), &layers.embed, &oracle["embed"])?;
            for (i, block) in layers.blocks.iter().enumerate() {
                let name = format!("block{}", i + 1);
                table.compare_matrix(&format!("{prefix}.{name}"), block, &oracle[&name])?;
            }
        }
        let tokvecs = pipeline.tok2vec().forward(&features);
        let scores = pipeline.tagger().scores(tokvecs.view());
        table.compare_matrix("tagger.scores", &scores, &doc.tagger_scores)?;
        let parser_vecs = parser.token_vectors(tokvecs.view());
        table.compare_matrix("parser.tokvecs", &parser_vecs, &doc.parser_tokvecs)?;

        let mut tokens: Vec<StateToken> = doc
            .is_space()
            .into_iter()
            .map(|is_space| StateToken {
                is_space,
                ..StateToken::default()
            })
            .collect();
        tokens[0].sent_start = 1;
        let pre = parser.precompute(parser_vecs.view());
        let steps = Steps {
            layer: "parser.steps",
            model: parser,
            pre: &pre,
            system: parser_moves,
        };
        steps.compare(&mut table, &tokens, &doc.parser_steps)?;
        for (t, &s) in tokens.iter_mut().zip(&doc.sent_starts) {
            t.sent_start = s;
        }
        let ner_vecs = ner.token_vectors(ner_t2v.forward(&features).view());
        let pre = ner.precompute(ner_vecs.view());
        let steps = Steps {
            layer: "ner.steps",
            model: ner,
            pre: &pre,
            system: ner_moves,
        };
        steps.compare(&mut table, &tokens, &doc.ner_steps)?;
    }
    table.print_and_check();
    Ok(())
}

#[test]
#[ignore = "needs OT_SPACY_PACKAGE_DIR (the model weights are not committed)"]
fn every_layer_matches_thinc() -> TestResult {
    every_layer(Set::InHouse)
}

#[test]
#[ignore = "needs OT_SPACY_PACKAGE_DIR and the Earnings-21 goldens outside git"]
fn every_layer_matches_thinc_on_earnings21() -> TestResult {
    every_layer(Set::Earnings21)
}
