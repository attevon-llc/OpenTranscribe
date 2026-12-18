//! Complete linkage and the flat cut against scipy, on a committed golden.
//!
//! `golden/xs8_speaker.json` holds the condensed float32 cosine-distance matrix of the 32
//! `speaker` vectors of the XS-8 recordings (distances only: no voice vector is in git), scipy
//! 1.x's merge heights, and its `fcluster(t = 1 - threshold, "distance")` labels at five
//! thresholds. Regenerate with `scripts/bench/speaker_bank/cluster_oracle.py golden`.

use crate::common::first_appearance;
use ot_cluster::flat::flat_cut;
use ot_cluster::linkage::complete;
use serde::Deserialize;

#[derive(Deserialize)]
struct Case {
    threshold: f64,
    labels: Vec<u32>,
}

#[derive(Deserialize)]
struct Golden {
    n: usize,
    condensed_f32: Vec<f32>,
    merge_heights: Vec<f64>,
    cases: Vec<Case>,
}

fn golden() -> Golden {
    let text = include_str!("../golden/xs8_speaker.json");
    serde_json::from_str(text).unwrap()
}

#[test]
fn merge_heights_equal_scipys() {
    let g = golden();
    assert_eq!(g.condensed_f32.len(), g.n * (g.n - 1) / 2);
    let mut distances = g.condensed_f32.clone();
    let z = complete(&mut distances, g.n);
    let ours: Vec<f64> = z
        .steps()
        .iter()
        .map(|s| f64::from(s.dissimilarity))
        .collect();
    assert_eq!(ours, g.merge_heights);
}

fn labels_at(g: &Golden, max_distance: f64) -> Vec<u32> {
    let mut distances = g.condensed_f32.clone();
    let z = complete(&mut distances, g.n);
    first_appearance(&flat_cut(&z, max_distance).unwrap().labels)
}

#[test]
fn flat_labels_equal_scipys_at_five_thresholds() {
    let g = golden();
    let counts: Vec<u32> = g
        .cases
        .iter()
        .map(|c| c.labels.iter().max().unwrap() + 1)
        .collect();
    assert!(
        counts.windows(2).all(|w| w[0] < w[1]),
        "the thresholds must give different cluster counts: {counts:?}"
    );
    for case in &g.cases {
        assert_eq!(
            labels_at(&g, 1.0 - case.threshold),
            case.labels,
            "threshold {}",
            case.threshold
        );
    }
}

#[test]
fn cutting_at_the_threshold_instead_of_its_complement_is_wrong() {
    let g = golden();
    let wrong = g
        .cases
        .iter()
        .filter(|c| labels_at(&g, c.threshold) != c.labels)
        .count();
    assert!(wrong >= 4, "{wrong} of 5 cases tell the two cuts apart");
}
