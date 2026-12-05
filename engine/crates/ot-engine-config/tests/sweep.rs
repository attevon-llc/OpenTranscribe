//! The wave-sweep operator file resolves every pending row of the 3080 Ti profile, and nothing
//! else does: the profiles still refuse to serve without it.

use std::path::{Path, PathBuf};

use ot_engine_config::{GpuFacts, LoadInputs, MapEnv, check_file, load};

fn config_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../config")
}

fn sweep() -> PathBuf {
    config_dir().join("operator.sweep.toml")
}

fn card() -> Option<GpuFacts> {
    Some(GpuFacts {
        name: "NVIDIA GeForce RTX 3080 Ti".into(),
        total_mb: 12_288,
    })
}

#[test]
fn the_header_marks_every_value_sweep_only_and_not_measured() {
    let text = std::fs::read_to_string(sweep()).unwrap();
    assert!(
        text.starts_with("# SWEEP-ONLY, NOT MEASURED, replaced by M0."),
        "the first line must say what this file is"
    );
    let keys = text
        .lines()
        .filter(|l| l.contains(" = ") && !l.starts_with('#'))
        .count();
    let marked = text
        .lines()
        .filter(|l| l.starts_with("# SWEEP-ONLY ("))
        .count();
    assert!(keys > 0);
    assert_eq!(keys, marked, "every value needs its own SWEEP-ONLY comment");
}

#[test]
fn it_clears_every_pending_row_of_the_3080ti_profile_and_fits_the_card() {
    let sweep = sweep();
    let without = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::default(),
        gpu: card(),
    })
    .unwrap();
    assert_eq!(without.profile, "rtx3080ti-12g");
    assert!(
        !without.pending.is_empty(),
        "the profile alone must stay pending"
    );

    let with = load(&LoadInputs {
        operator_file: Some(&sweep),
        env: &MapEnv::default(),
        gpu: card(),
    })
    .unwrap();
    assert!(with.pending.is_empty(), "still pending: {:?}", with.pending);
    with.require_resolved().unwrap();
    let (committed, budget) = (
        with.budget.committed_mb.unwrap(),
        with.budget.budget_mb.unwrap(),
    );
    assert!(committed <= budget, "{committed} of {budget} MB");
}

#[test]
fn every_row_the_defaults_leave_pending_is_covered_by_the_file_alone() {
    let checked = check_file(&sweep()).unwrap();
    assert!(checked.pending.is_empty(), "{:?}", checked.pending);
}
