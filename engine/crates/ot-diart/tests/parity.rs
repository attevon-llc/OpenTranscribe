//! Parity with diart at its pinned commit (live prior-art plan section 3, rows P4 and P5).
//!
//! The goldens are written by lane L4-PV's `scripts/live_goldens/gen_diart.py`, which imports the
//! unmodified reference (`OnlineSpeakerClustering.identify`, `DelayedAggregation`, `Binarize`)
//! under CPU torch in a throwaway container, and sit in
//! `engine/crates/ot-engine-live/tests/fixtures/diart/{clustering,clustering_many,aggregation}.json`. The model
//! step is out of scope (declared deviation D-C1): the clustering goldens give embeddings, the
//! aggregation goldens give permuted windows.
//!
//! Every test first checks the golden's **manifest** against what this repository pins, so a
//! golden made from another reference commit, other file contents, other library versions or
//! another generator (and therefore another seed) cannot pass:
//!
//! - `references.diart` (commit and the sha256 of each reference file) equals `refs.toml`;
//! - `generator.sha256` equals the hash of `gen_diart.py` on disk, and the `SEED` that file
//!   holds is the one this test was written against (a different seed means different cases);
//! - `python`, `torch`, `numpy` and `pyannote.core` equal the versions
//!   `run_diart_container.sh` installs.
//!
//! # Speaker cap
//!
//! diart's table holds `max_speakers` rows (default 20); this port's is unbounded unless a cap
//! is set (the owner's requirement: any number of speakers). The goldens run diart's own
//! defaults, so the clustering cases run with `Some(cap)`; a case whose table never filled is
//! run again with no cap and must give the same golden answers. `clustering_many.json`
//! (`gen_diart_many.py`) is the case with a cap far above the speakers heard: 42 true voices,
//! `max_speakers` 200, which exercises the growing table against a reference that has all its
//! rows from the start.
//!
//! # Tolerances, and why
//!
//! | Quantity | Tolerance | Why |
//! |---|---|---|
//! | local -> global map, active centres, number and speaker of pieces | exact | They are decisions; the golden inputs are random reals, so no two costs tie |
//! | aggregated scores | 1e-9 | The port evaluates the same double expressions in the same order (crop indices, `numpy.hamming`, sequential sum over windows); the plan's 1e-5 allows for reordering that does not exist here, and a gap above 1e-9 is a bug to find |
//! | piece start and end | 1e-9 s | Same expressions; the plan's "one frame" would hide a wrong crop length, which is exactly a one-frame error |
//! | frame resolution and region start | 1e-12 s | Plain division of the same numbers |
//! | final centre rows | 1e-5 | The golden embeddings are f64, the port takes the f32 a model emits, so each is rounded once (at most 2^-24 of a value below 6, 3.6e-7); a centre sums at most a few dozen of them. Measured: both goldens pass at 1e-5, the plan's figure; a larger gap is a bug to find |
//! | sum of all centres (`centers_checksum`) | 1e-5 | The same rounding, summed over every centre; passes at the plan's 1e-5 on all 42-speaker steps too |
//!
//! These tests carry `#[ignore]` only while the goldens are not on this branch; they are
//! un-ignored by the merge that brings them in (a missing directory is then a failure, not a
//! skip).
//!
//! # The second, independent check (a wave run)
//!
//! Parity on synthetic windows does not show that the port is *useful*. The wave also scores the
//! port's online DER on AMI test-16 against diart's published numbers for the same configuration
//! and against our batch speakrs diarization on the same clips; the commands are in the L4-C1
//! report and the live plan's rows T8 and T9.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test code: a failed unwrap or panic is a failed test"
)]

use std::path::{Path, PathBuf};

use ot_diart::{
    Buffer, ClusterConfig, DelayedAggregation, Embeddings, OnlineClustering, Scores, Segmentation,
    SlidingWindow, binarize,
};
use serde_json::Value;
use sha2::{Digest, Sha256};

const PINNED_COMMIT: &str = "392d53a1b0cd67701ecc20b683bb10614df2f7fc";
/// The `SEED` line of each golden's generator these tests were written against (the 42-speaker
/// generator derives its own from `gen_diart.py`'s).
const SEEDS: [(&str, &str); 3] = [
    ("clustering.json", "20261206"),
    ("aggregation.json", "20261206"),
    ("clustering_many.json", "base.SEED + 200"),
];
/// The library versions `run_diart_container.sh` installs and the goldens record.
const LOCKED: [(&str, &str); 4] = [
    ("python", "3.12"),
    ("torch", "2.11.0"),
    ("numpy", "2.4.6"),
    ("pyannote.core", "6.1.0"),
];
const SCORE_TOL: f64 = 1e-9;
const EDGE_TOL_S: f64 = 1e-9;
const RESOLUTION_TOL_S: f64 = 1e-12;
const CENTER_TOL: f64 = 1e-5;
const CHECKSUM_TOL: f64 = 1e-5;

fn repo() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..")
}

fn load(name: &str) -> Value {
    let path = repo()
        .join("engine/crates/ot-engine-live/tests/fixtures/diart")
        .join(name);
    let bytes = std::fs::read(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    let golden: Value = serde_json::from_slice(&bytes).unwrap();
    check_manifest(&golden, name);
    golden
}

/// The golden was made from exactly what the repository pins.
fn check_manifest(golden: &Value, name: &str) {
    let refs: toml::Table = std::fs::read_to_string(repo().join("scripts/live_goldens/refs.toml"))
        .unwrap()
        .parse()
        .unwrap();
    let pinned = &refs["ref"]["diart"];
    let recorded = &golden["references"]["diart"];
    assert_eq!(
        recorded["commit"], PINNED_COMMIT,
        "{name}: reference commit"
    );
    assert_eq!(
        pinned["commit"].as_str(),
        Some(PINNED_COMMIT),
        "refs.toml moved: update this test"
    );
    let pinned_files = pinned["files"].as_table().unwrap();
    let recorded_files = recorded["files"].as_object().unwrap();
    assert_eq!(
        recorded_files.len(),
        pinned_files.len(),
        "{name}: pinned file set"
    );
    for (path, hash) in pinned_files {
        assert_eq!(
            recorded_files[path].as_str(),
            hash.as_str(),
            "{name}: sha256 of {path}"
        );
    }
    let generator =
        std::fs::read(repo().join(golden["generator"]["path"].as_str().unwrap())).unwrap();
    assert_eq!(
        golden["generator"]["sha256"].as_str().unwrap(),
        Sha256::digest(&generator)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>(),
        "{name}: the golden is stale against its generator"
    );
    let source = String::from_utf8(generator).unwrap();
    let seed = source
        .lines()
        .find_map(|l| l.strip_prefix("SEED = "))
        .unwrap();
    let (_, want_seed) = SEEDS.iter().find(|(n, _)| *n == name).unwrap();
    assert_eq!(seed, *want_seed, "{name}: the generator's seed changed");
    for (key, want) in LOCKED {
        assert_eq!(
            golden["versions"][key].as_str(),
            Some(want),
            "{name}: recorded {key} version"
        );
    }
}

fn f(v: &Value) -> f64 {
    v.as_f64().unwrap()
}

fn floats(v: &Value) -> Vec<f64> {
    v.as_array().unwrap().iter().map(f).collect()
}

fn close(what: &str, got: f64, want: f64, tol: f64) {
    assert!(
        (got - want).abs() <= tol,
        "{what}: {got} vs {want} (tolerance {tol})"
    );
}

fn pairs(v: &Value) -> Vec<(usize, usize)> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|p| {
            (
                p[0].as_u64().unwrap() as usize,
                p[1].as_u64().unwrap() as usize,
            )
        })
        .collect()
}

#[test]
#[ignore = "goldens are on L4-PV's branch, not this one yet; un-ignore when they merge"]
fn clustering_matches_diart() {
    let cases = ["clustering.json", "clustering_many.json"].map(load);
    for case in cases.iter().flat_map(|g| g["cases"].as_array().unwrap()) {
        let cap = case["params"]["max_speakers"].as_u64().unwrap() as usize;
        let filled = case["final_centers"]["indices"].as_array().unwrap().len() >= cap;
        // diart's table is never unbounded; where its cap never bound, the unbounded clustering
        // must decide the same, so it is checked against the same golden.
        let caps = if filled {
            vec![Some(cap)]
        } else {
            vec![Some(cap), None]
        };
        for max_speakers in caps {
            check_clustering_case(case, max_speakers);
        }
    }
}

fn check_clustering_case(case: &Value, max_speakers: Option<usize>) {
    {
        let name = &format!(
            "{} (max_speakers {max_speakers:?})",
            case["name"].as_str().unwrap()
        );
        let p = &case["params"];
        let (locals, dim) = (
            case["local_speakers"].as_u64().unwrap() as usize,
            case["dim"].as_u64().unwrap() as usize,
        );
        let mut clustering = OnlineClustering::new(ClusterConfig {
            tau_active: f(&p["tau_active"]),
            rho_update: f(&p["rho_update"]),
            delta_new: f(&p["delta_new"]),
            max_speakers,
        })
        .unwrap();
        for (k, step) in case["steps"].as_array().unwrap().iter().enumerate() {
            let at = format!("{name} step {k}");
            let rows = step["segmentation"].as_array().unwrap();
            let seg_values = rows.iter().flat_map(floats).map(|v| v as f32).collect();
            let seg = Segmentation::new(rows.len(), locals, seg_values).unwrap();
            let emb_values: Vec<f32> = step["embeddings"]
                .as_array()
                .unwrap()
                .iter()
                .flat_map(|e| {
                    if e.is_null() {
                        vec![f32::NAN; dim]
                    } else {
                        floats(e).into_iter().map(|v| v as f32).collect()
                    }
                })
                .collect();
            let emb = Embeddings::new(locals, dim, emb_values).unwrap();
            let map = clustering.identify(&seg, &emb).unwrap();
            let got: Vec<(usize, usize)> = (0..locals)
                .filter_map(|l| map.target(l).map(|g| (l, g)))
                .collect();
            assert_eq!(got, pairs(&step["map"]), "{at}: map");
            let active: Vec<usize> = step["active_centers"]
                .as_array()
                .unwrap()
                .iter()
                .map(|c| c.as_u64().unwrap() as usize)
                .collect();
            assert_eq!(clustering.active_centers(), active, "{at}: active centres");
            close(
                &format!("{at}: centre checksum"),
                clustering.centers().iter().sum(),
                f(&step["centers_checksum"]),
                CHECKSUM_TOL,
            );
        }
        let rows = case["final_centers"]["rows"].as_array().unwrap();
        for (row, &c) in rows.iter().zip(&clustering.active_centers()) {
            for (i, want) in floats(row).into_iter().enumerate() {
                close(
                    &format!("{name}: centre {c}[{i}]"),
                    clustering.centers()[c * dim + i],
                    want,
                    CENTER_TOL,
                );
            }
        }
    }
}

#[test]
#[ignore = "goldens are on L4-PV's branch, not this one yet; un-ignore when they merge"]
fn aggregation_and_binarise_match_diart() {
    let golden = load("aggregation.json");
    let (window_s, step_s) = (f(&golden["window_s"]), f(&golden["step_s"]));
    let threshold = f(&golden["binarize_threshold"]);
    let frames = golden["frames"].as_u64().unwrap() as usize;
    let inputs = golden["inputs"].as_array().unwrap();
    for run in golden["runs"].as_array().unwrap() {
        let latency = f(&run["latency"]);
        let aggregation = DelayedAggregation::new(step_s, latency).unwrap();
        assert_eq!(
            run["overlapping_windows"].as_u64().unwrap() as usize,
            aggregation.num_overlapping_windows()
        );
        let mut buffers: Vec<Buffer> = Vec::new();
        for (i, (data, step)) in inputs
            .iter()
            .zip(run["steps"].as_array().unwrap())
            .enumerate()
        {
            let at = format!("latency {latency} step {i}");
            let values: Vec<f64> = data.as_array().unwrap().iter().flat_map(floats).collect();
            let scores = Scores::new(frames, 3, values).unwrap();
            let grid = SlidingWindow::contiguous(i as f64 * step_s, window_s / frames as f64);
            buffers.push(Buffer::new(scores, grid).unwrap());
            assert_eq!(
                buffers.len() as u64,
                step["buffer_len"].as_u64().unwrap(),
                "{at}: buffer length"
            );
            let out = aggregation.aggregate(&buffers).unwrap();
            if buffers.len() == aggregation.num_overlapping_windows() {
                buffers.remove(0);
            }
            close(
                &format!("{at}: start"),
                out.window.start,
                f(&step["start"]),
                RESOLUTION_TOL_S,
            );
            close(
                &format!("{at}: resolution"),
                out.window.step,
                f(&step["resolution"]),
                RESOLUTION_TOL_S,
            );
            let want: Vec<Vec<f64>> = step["scores"]
                .as_array()
                .unwrap()
                .iter()
                .map(floats)
                .collect();
            assert_eq!(out.scores.frames(), want.len(), "{at}: rows");
            for (r, row) in want.iter().enumerate() {
                for (s, &w) in row.iter().enumerate() {
                    close(
                        &format!("{at}: score[{r}][{s}]"),
                        out.scores.row(r)[s],
                        w,
                        SCORE_TOL,
                    );
                }
            }
            let mut pieces: Vec<(f64, f64, usize)> = binarize(&out.scores, &out.window, threshold)
                .iter()
                .map(|p| (p.start, p.end, p.speaker))
                .collect();
            pieces.sort_by(|a, b| {
                a.0.total_cmp(&b.0)
                    .then(a.1.total_cmp(&b.1))
                    .then(a.2.cmp(&b.2))
            });
            let segments = step["segments"].as_array().unwrap();
            assert_eq!(pieces.len(), segments.len(), "{at}: number of pieces");
            for (p, s) in pieces.iter().zip(segments) {
                assert_eq!(p.2 as u64, s[2].as_u64().unwrap(), "{at}: piece speaker");
                close(&format!("{at}: piece start"), p.0, f(&s[0]), EDGE_TOL_S);
                close(&format!("{at}: piece end"), p.1, f(&s[1]), EDGE_TOL_S);
            }
        }
    }
}
