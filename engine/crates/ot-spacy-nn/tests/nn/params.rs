//! Every parameter array read natively equals, byte for byte, what spaCy loaded
//! (`fixtures/params.sha256.json`, keyed `component/node index/name` in `Model.walk()` order).

use std::collections::BTreeMap;

use ot_spacy_nn::thinc_bytes::ThincModel;
use sha2::{Digest, Sha256};

use crate::common::{TestResult, fixtures, package_dir};

#[test]
#[ignore = "needs OT_SPACY_PACKAGE_DIR (the model weights are not committed)"]
fn every_parameter_matches_the_oracle_hash() -> TestResult {
    let want: BTreeMap<String, String> =
        serde_json::from_slice(&std::fs::read(fixtures().join("params.sha256.json"))?)?;
    let mut got = BTreeMap::new();
    for component in ["tok2vec", "tagger", "parser", "ner"] {
        let bytes = std::fs::read(package_dir()?.join(component).join("model"))?;
        let model = ThincModel::from_bytes(&bytes)?;
        for (index, node) in model.nodes.iter().enumerate() {
            for (name, param) in &node.params {
                if let Some(param) = param {
                    let digest = Sha256::digest(param.to_le_bytes());
                    let hex: String = digest.iter().map(|b| format!("{b:02x}")).collect();
                    got.insert(format!("{component}/{index}/{name}"), hex);
                }
            }
        }
    }
    assert_eq!(got.len(), 66, "parameter count");
    let differ: Vec<&String> = want
        .keys()
        .filter(|k| got.get(*k) != want.get(*k))
        .collect();
    assert!(
        differ.is_empty(),
        "{} parameters differ: {differ:?}",
        differ.len()
    );
    assert_eq!(
        got.keys().collect::<Vec<_>>(),
        want.keys().collect::<Vec<_>>()
    );
    Ok(())
}
