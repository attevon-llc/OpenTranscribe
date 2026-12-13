use cudakit::{Matmul, MatmulAlgo, Operands, Output};

use crate::cuda::invariant::ProductKey;
use crate::cuda::rows::Site;

use super::*;

fn key(version: usize) -> TuneKey {
    TuneKey::new(
        "NVIDIA GeForce RTX 3080 Ti".to_owned(),
        "a1b2c3d4e5f60718293a4b5c6d7e8f90".to_owned(),
        "8.6".to_owned(),
        version,
        "0123456789abcdef0123456789abcdef".to_owned(),
    )
}

/// The entry name of a product at `rows`: the whole spec, as the per-row-count plans name it.
fn spec(rows: usize) -> String {
    format!(
        "{:?}",
        Matmul::linear(rows, 1280, 1280, Operands::F16).with_output(Output::F16)
    )
}

#[test]
fn the_file_name_carries_device_capability_card_version_and_model() {
    assert_eq!(
        key(130_400).file_name(),
        "nvidia_geforce_rtx_3080_ti-sm86-a1b2c3d4-130400-0123456789abcdef.json"
    );
}

/// Saves one algorithm under `saved`, copies that file over the name `wanted` looks for (as a
/// restored backup or a copied volume would), and returns how `wanted` found it.
fn found_under(saved: &TuneKey, wanted: &TuneKey) -> (Origin, Option<MatmulAlgo>) {
    let dir = tempfile::tempdir().unwrap();
    let mut old = TuneTable::open(dir.path(), saved.clone());
    old.record(spec(8), MatmulAlgo([7; 8]));
    old.save().unwrap();
    if saved.path(dir.path()) != wanted.path(dir.path()) {
        std::fs::copy(saved.path(dir.path()), wanted.path(dir.path())).unwrap();
    }
    let table = TuneTable::open(dir.path(), wanted.clone());
    (table.origin().clone(), table.get(&spec(8)))
}

#[test]
fn a_file_of_another_card_capability_or_build_is_never_applied() {
    let base = key(1);
    let other_card = TuneKey {
        card: "ffffffffffffffffffffffffffffffff".to_owned(),
        ..base.clone()
    };
    let other_capability = TuneKey {
        capability: "8.9".to_owned(),
        ..base.clone()
    };
    let other_build = TuneKey {
        build: "0.0.0-other".to_owned(),
        ..base.clone()
    };
    let other_model = TuneKey {
        model: "fedcba9876543210fedcba9876543210".to_owned(),
        ..base.clone()
    };
    for wanted in [other_card, other_capability, other_build, other_model] {
        let (origin, algo) = found_under(&base, &wanted);
        assert!(matches!(origin, Origin::Stale(_)), "{wanted:?}: {origin:?}");
        assert_eq!(algo, None, "{wanted:?} reused a stale algorithm");
    }
    // The same key reuses the saved choice: what a restart on the same card does.
    let (origin, algo) = found_under(&base, &base);
    assert_eq!(origin, Origin::Loaded(1));
    assert_eq!(algo, Some(MatmulAlgo([7; 8])));
}

#[test]
fn the_build_in_a_key_is_this_crates_version() {
    assert_eq!(key(1).build, env!("CARGO_PKG_VERSION"));
}

#[test]
fn a_truncated_file_is_stale_and_the_next_save_replaces_it() {
    let dir = tempfile::tempdir().unwrap();
    let mut good = TuneTable::open(dir.path(), key(1));
    good.record(spec(8), MatmulAlgo([5; 8]));
    good.save().unwrap();
    let path = key(1).path(dir.path());
    let text = std::fs::read_to_string(&path).unwrap();
    std::fs::write(&path, &text[..text.len() / 2]).unwrap();

    let mut table = TuneTable::open(dir.path(), key(1));
    assert!(
        matches!(table.origin(), Origin::Stale(_)),
        "{:?}",
        table.origin()
    );
    assert!(table.is_empty());
    table.record(spec(8), MatmulAlgo([6; 8]));
    assert!(table.save().unwrap());
    assert_eq!(
        TuneTable::open(dir.path(), key(1)).get(&spec(8)),
        Some(MatmulAlgo([6; 8]))
    );
    let leftovers: Vec<_> = std::fs::read_dir(path.parent().unwrap())
        .unwrap()
        .map(|e| e.unwrap().file_name())
        .collect();
    assert_eq!(
        leftovers.len(),
        1,
        "a temporary file stayed behind: {leftovers:?}"
    );
}

#[test]
fn a_saved_table_is_loaded_back_for_the_same_key() {
    let dir = tempfile::tempdir().unwrap();
    let mut table = TuneTable::open(dir.path(), key(1));
    assert_eq!(table.origin(), &Origin::Missing);
    table.record(spec(8), MatmulAlgo([1, 2, 3, 4, 5, 6, 7, 8]));
    table.record(spec(40), MatmulAlgo([9; 8]));
    assert!(table.save().unwrap());
    assert!(!table.save().unwrap(), "nothing new to write");

    let again = TuneTable::open(dir.path(), key(1));
    assert_eq!(again.origin(), &Origin::Loaded(2));
    assert_eq!(
        again.get(&spec(8)),
        Some(MatmulAlgo([1, 2, 3, 4, 5, 6, 7, 8]))
    );
    assert_eq!(again.get(&spec(16)), None);
}

#[test]
fn a_tune_file_of_another_cublaslt_version_is_not_reused() {
    let dir = tempfile::tempdir().unwrap();
    let mut old = TuneTable::open(dir.path(), key(120_000));
    old.record(spec(8), MatmulAlgo([7; 8]));
    old.save().unwrap();

    // The new library's file is a different name, so nothing is found...
    let fresh = TuneTable::open(dir.path(), key(130_400));
    assert_eq!(fresh.origin(), &Origin::Missing);
    assert_eq!(fresh.get(&spec(8)), None);

    // ...and an old file copied over the new name is recognised by its contents and ignored.
    std::fs::copy(key(120_000).path(dir.path()), key(130_400).path(dir.path())).unwrap();
    let mut copied = TuneTable::open(dir.path(), key(130_400));
    assert!(
        matches!(copied.origin(), Origin::Stale(_)),
        "{:?}",
        copied.origin()
    );
    assert_eq!(copied.get(&spec(8)), None, "a stale algorithm was reused");

    // Tuning again replaces it with the right key.
    copied.record(spec(8), MatmulAlgo([3; 8]));
    copied.save().unwrap();
    let replaced = TuneTable::open(dir.path(), key(130_400));
    assert_eq!(replaced.origin(), &Origin::Loaded(1));
    assert_eq!(replaced.get(&spec(8)), Some(MatmulAlgo([3; 8])));
}

#[test]
fn an_unreadable_file_is_stale_not_an_error() {
    let dir = tempfile::tempdir().unwrap();
    let path = key(1).path(dir.path());
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(&path, "{ not json").unwrap();
    assert!(matches!(
        TuneTable::open(dir.path(), key(1)).origin(),
        Origin::Stale(_)
    ));
}

#[test]
fn a_v1_file_whose_entries_are_per_row_count_products_is_ignored_and_replaced() {
    let dir = tempfile::tempdir().unwrap();
    let path = key(1).path(dir.path());
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    let v1 = serde_json::json!({
        "schema": "ot-whisper-tune/v1",
        "key": key(1),
        "entries": [{"spec": spec(8), "algo": [1, 2, 3, 4, 5, 6, 7, 8]}],
    });
    std::fs::write(&path, v1.to_string()).unwrap();

    let mut table = TuneTable::open(dir.path(), key(1));
    assert!(
        matches!(table.origin(), Origin::Stale(_)),
        "{:?}",
        table.origin()
    );
    assert!(table.is_empty(), "a per-row-count algorithm was reused");
    table.record(spec(8), MatmulAlgo([4; 8]));
    assert!(table.save().unwrap());
    assert_eq!(
        TuneTable::open(dir.path(), key(1)).origin(),
        &Origin::Loaded(1)
    );
}

#[test]
fn one_entry_serves_every_row_count_of_a_product_key() {
    let dir = tempfile::tempdir().unwrap();
    let product = |rows: usize| {
        ProductKey::of(
            Site::Decoder,
            &Matmul::linear(rows, 3840, 1280, Operands::F16).with_output(Output::F16),
        )
        .to_string()
    };
    let mut table = TuneTable::open(dir.path(), key(1));
    table.record(product(5), MatmulAlgo([6; 8]));
    table.record(product(40), MatmulAlgo([6; 8]));
    assert_eq!(table.len(), 1, "rows made two entries of one product");
    table.save().unwrap();
    let again = TuneTable::open(dir.path(), key(1));
    assert_eq!(again.get(&product(17)), Some(MatmulAlgo([6; 8])));
}
