//! Leg C-2: the Rust clustering against scipy on the speaker bank's own vectors.
//!
//! `docs/results/benchmarks/v080/bank/cluster_oracle_b3_*.json` hold scipy's labels, each
//! cluster's largest pairwise distance and every merge height at or under the cut for the
//! bank's B3 recordings (`scripts/bench/speaker_bank/cluster_oracle.py oracle`). The vectors are not in
//! git: these tests read them from the bank by path (`OT_SPEAKER_BANK_ROOT`, default the main
//! checkout's `benchmark/speaker_bank`), check each file's sha256 against the oracle's, and
//! **fail** when the bank is absent. They are `#[ignore]`d so a gate without the bank passes;
//! run them with `cargo test -p ot-cluster --test cluster -- --ignored`.
//!
//! Required: identical labels, and every height within 1e-6 of scipy's.

use std::fs;
use std::path::{Path, PathBuf};

use ot_cluster::gram::BlockedGram;
use ot_cluster::{Options, Request, cluster_complete};
use safetensors::{Dtype, SafeTensors};
use serde::Deserialize;
use sha2::{Digest, Sha256};

use crate::common::dense;

const DEFAULT_BANK: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../../benchmark/speaker_bank"
);
const HEIGHT_TOLERANCE: f64 = 1e-6;

#[derive(Deserialize)]
struct Recording {
    dataset: String,
    id: String,
    rows: usize,
    safetensors_sha256: String,
}

#[derive(Deserialize)]
struct Oracle {
    key_id: String,
    threshold: f64,
    recordings: Vec<Recording>,
    labels: Vec<u32>,
    cluster_max_distance: Vec<f64>,
    merge_heights_le_cut: Vec<f64>,
}

fn oracles() -> Vec<(PathBuf, Oracle)> {
    let dir =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../docs/results/benchmarks/v080/bank");
    let mut files: Vec<PathBuf> = fs::read_dir(&dir)
        .unwrap()
        .map(|e| e.unwrap().path())
        .filter(|p| {
            p.file_name()
                .and_then(|n| n.to_str())
                .is_some_and(|n| n.starts_with("cluster_oracle_b3_"))
        })
        .collect();
    files.sort();
    assert!(!files.is_empty(), "no oracle files in {}", dir.display());
    files
        .into_iter()
        .map(|p| {
            let oracle = serde_json::from_slice(&fs::read(&p).unwrap()).unwrap();
            (p, oracle)
        })
        .collect()
}

/// The oracle's vectors in its row order, and one id per row that sorts the same way.
fn load(oracle: &Oracle) -> (Vec<Vec<u8>>, Vec<f32>) {
    let root = std::env::var("OT_SPEAKER_BANK_ROOT").unwrap_or_else(|_| DEFAULT_BANK.to_owned());
    let mut ids = Vec::new();
    let mut vectors = Vec::new();
    for (index, rec) in oracle.recordings.iter().enumerate() {
        let path = Path::new(&root)
            .join("sets")
            .join(&oracle.key_id)
            .join(&rec.dataset)
            .join(format!("{}.safetensors", rec.id));
        let read = fs::read(&path);
        assert!(
            read.is_ok(),
            "the bank is required: {}: {:?}",
            path.display(),
            read.as_ref().err()
        );
        let bytes = read.unwrap();
        let digest: String = Sha256::digest(&bytes)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        assert_eq!(digest, rec.safetensors_sha256, "{} changed", path.display());
        let tensors = SafeTensors::deserialize(&bytes).unwrap();
        let view = tensors.tensor("vectors").unwrap();
        assert_eq!(view.dtype(), Dtype::F32);
        assert_eq!(view.shape(), [rec.rows, 256]);
        vectors.extend(
            view.data()
                .chunks_exact(4)
                .map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])),
        );
        ids.extend((0..rec.rows).map(|row| format!("{index:04}/{row:08}").into_bytes()));
    }
    (ids, vectors)
}

#[test]
#[ignore = "leg C-2: reads the speaker bank by path"]
fn labels_and_heights_equal_scipy_on_the_b3_sets() {
    for (path, oracle) in oracles() {
        let name = path.file_name().unwrap().to_string_lossy().into_owned();
        let (ids, vectors) = load(&oracle);
        assert_eq!(ids.len(), oracle.labels.len(), "{name}");
        for block in [7, 1024] {
            let request = Request {
                ids: &ids,
                vectors: &vectors,
                dim: 256,
                min_raw_cosine: oracle.threshold,
            };
            let reply =
                cluster_complete(&request, &Options::default(), &mut BlockedGram::new(block))
                    .unwrap();
            assert_eq!(reply.labels, oracle.labels, "{name}, block {block}");
            assert!(reply.invalid_rows.is_empty(), "{name}");
            assert_eq!(reply.clusters.len(), oracle.cluster_max_distance.len());
            for (g, expected) in reply.clusters.iter().zip(&oracle.cluster_max_distance) {
                let ours = 1.0 - g.min_cosine;
                assert!(
                    (ours - expected).abs() <= HEIGHT_TOLERANCE,
                    "{name}: {ours} vs {expected}"
                );
            }
        }
        let (dense_labels, heights) = dense(&vectors, 256, oracle.threshold);
        assert_eq!(dense_labels, oracle.labels, "{name}: the dense run");
        let mut within: Vec<f64> = heights
            .iter()
            .map(|&h| f64::from(h))
            .filter(|&h| h <= 1.0 - oracle.threshold)
            .collect();
        within.sort_by(f64::total_cmp);
        assert_eq!(within.len(), oracle.merge_heights_le_cut.len(), "{name}");
        for (a, b) in within.iter().zip(&oracle.merge_heights_le_cut) {
            assert!((a - b).abs() <= HEIGHT_TOLERANCE, "{name}: {a} vs {b}");
        }
    }
}

#[test]
#[ignore = "leg C-2: reads the speaker bank by path"]
fn the_oracle_files_cover_a_real_clustering() {
    let counts: Vec<usize> = oracles()
        .iter()
        .map(|(_, o)| o.merge_heights_le_cut.len())
        .collect();
    assert!(counts.iter().any(|&c| c > 200), "{counts:?}");
}
