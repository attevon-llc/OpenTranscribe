//! Per-layer numerics against thinc on the goldens: both tok2vec chains (embed and every
//! residual block), the tagger logits and the parser's token vectors. Bar: rel-L2 at most 1e-6 per document and
//! layer (plan section 4.3); the run also prints the share of bit-identical values.

use std::collections::BTreeMap;
use std::path::Path;

use ndarray::Array2;
use ot_spacy_nn::parser_model::ParserModel;
use ot_spacy_nn::tagger::Tagger;
use ot_spacy_nn::thinc_bytes::ThincModel;
use ot_spacy_nn::tok2vec::Tok2Vec;

use crate::common::{TestResult, agreement, goldens, matrix, package_dir};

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

fn tok2vec(dir: &Path, component: &str) -> TestResult<Tok2Vec> {
    let bytes = std::fs::read(dir.join(component).join("model"))?;
    Ok(Tok2Vec::from_model(&ThincModel::from_bytes(&bytes)?)?)
}

#[test]
#[ignore = "needs OT_SPACY_PACKAGE_DIR (the model weights are not committed)"]
fn every_layer_matches_thinc() -> TestResult {
    let dir = package_dir()?;
    let shared = tok2vec(&dir, "tok2vec")?;
    let ner_t2v = tok2vec(&dir, "ner")?;
    let tagger = Tagger::from_files(
        &std::fs::read(dir.join("tagger/model"))?,
        &std::fs::read(dir.join("tagger/cfg"))?,
    )?;
    let parser = ParserModel::from_bytes(&std::fs::read(dir.join("parser/model"))?)?;
    let mut table = Table::default();
    for doc in goldens()? {
        let features = doc.features();
        for (prefix, t2v, oracle) in [
            ("tok2vec", &shared, &doc.tok2vec),
            ("ner.tok2vec", &ner_t2v, &doc.ner_tok2vec),
        ] {
            let layers = t2v.forward_layers(&features);
            table.compare_matrix(&format!("{prefix}.embed"), &layers.embed, &oracle["embed"])?;
            for (i, block) in layers.blocks.iter().enumerate() {
                let name = format!("block{}", i + 1);
                table.compare_matrix(&format!("{prefix}.{name}"), block, &oracle[&name])?;
            }
        }
        let tokvecs = shared.forward(&features);
        let scores = tagger.scores(tokvecs.view());
        table.compare_matrix("tagger.scores", &scores, &doc.tagger_scores)?;
        let parser_vecs = parser.token_vectors(tokvecs.view());
        table.compare_matrix("parser.tokvecs", &parser_vecs, &doc.parser_tokvecs)?;
    }
    table.print_and_check();
    Ok(())
}
