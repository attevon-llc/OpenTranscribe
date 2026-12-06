use cudakit::{Matmul, MatmulAlgo, Operands, Output};

use crate::cuda::invariant::ProductKey;
use crate::cuda::rows::Site;

use super::*;

fn key(version: usize) -> TuneKey {
    TuneKey {
        device: "NVIDIA GeForce RTX 3080 Ti".to_owned(),
        cublaslt_version: version,
        model: "0123456789abcdef0123456789abcdef".to_owned(),
    }
}

/// The entry name of a product at `rows`: the whole spec, as the per-row-count plans name it.
fn spec(rows: usize) -> String {
    format!(
        "{:?}",
        Matmul::linear(rows, 1280, 1280, Operands::F16).with_output(Output::F16)
    )
}

#[test]
fn the_file_name_carries_device_version_and_model() {
    assert_eq!(
        key(130_400).file_name(),
        "nvidia_geforce_rtx_3080_ti-130400-0123456789abcdef.json"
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
