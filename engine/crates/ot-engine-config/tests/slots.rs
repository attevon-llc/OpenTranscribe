//! The operator files of the engines `--gpu-scale` adds (`engine/config/slots/`, mounted by
//! `deploy/compose/docker-compose.engine-scale.yml`): each loads over the defaults and gives its engine a speakrs
//! tune file of its own, so two cards never share one (speakrs keys a tune file by the device and
//! re-tunes when another card's key is in it).

#![expect(clippy::unwrap_used, reason = "a failed load is a failed test")]

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};

use ot_engine_config::{LoadInputs, MapEnv, load};

/// The engines after `ot-engine`, as `scripts/lib/engine-scale.sh` names them.
const SLOTS: [&str; 3] = ["ot-engine-b", "ot-engine-c", "ot-engine-d"];

fn slot_file(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../config/slots")
        .join(format!("{name}.toml"))
}

fn tune_file(operator_file: Option<&Path>) -> String {
    load(&LoadInputs {
        operator_file,
        env: &MapEnv::default(),
        gpu: None,
    })
    .unwrap()
    .config
    .models
    .speakrs_community1
    .tune_file
}

#[test]
fn every_engine_has_a_tune_file_of_its_own() {
    let first = tune_file(None);
    let mut seen = BTreeSet::from([first]);
    for slot in SLOTS {
        let file = slot_file(slot);
        let tune = tune_file(Some(&file));
        assert_eq!(
            tune,
            format!("/models/engine/tune/speakrs-{slot}.json"),
            "{slot}"
        );
        assert!(seen.insert(tune), "{slot} shares a tune file");
    }
}
