//! `cluster_complete` end to end on constructed vectors: the contract of the call.

use crate::common::dense;
use ot_cluster::gram::BlockedGram;
use ot_cluster::{ClusterError, Options, Request, cluster_complete};
use proptest::prelude::*;

const DIM: usize = 16;

/// `groups` directions with `per` noisy copies each, in a fixed pseudo-random order.
fn blobs(groups: usize, per: usize, noise: f32, seed: u64) -> Vec<f32> {
    let mut state = seed | 1;
    let mut next = move || {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        (state >> 11) as f32 / (1_u64 << 53) as f32 * 2.0 - 1.0
    };
    let centres: Vec<Vec<f32>> = (0..groups)
        .map(|_| (0..DIM).map(|_| next()).collect())
        .collect();
    let mut rows = Vec::new();
    for i in 0..groups * per {
        rows.extend(centres[i % groups].iter().map(|c| c + noise * next()));
    }
    rows
}

fn ids(n: usize) -> Vec<Vec<u8>> {
    (0..n).map(|i| format!("id{i:05}").into_bytes()).collect()
}

fn run(ids: &[Vec<u8>], vectors: &[f32], threshold: f64) -> ot_cluster::Reply {
    let request = Request {
        ids,
        vectors,
        dim: DIM,
        min_raw_cosine: threshold,
    };
    cluster_complete(&request, &Options::default(), &mut BlockedGram::default()).unwrap()
}

#[test]
fn components_equal_the_dense_run() {
    let vectors = blobs(6, 12, 0.8, 7);
    let ids = ids(72);
    for threshold in [0.2, 0.5, 0.75, 0.9] {
        let reply = run(&ids, &vectors, threshold);
        let (labels, _) = dense(&vectors, DIM, threshold);
        assert_eq!(reply.labels, labels, "threshold {threshold}");
        assert_eq!(reply.diagnostics.vectors, 72);
        assert!(reply.invalid_rows.is_empty());
    }
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(48))]

    #[test]
    fn components_equal_the_dense_run_for_random_inputs(
        groups in 1_usize..8,
        per in 1_usize..9,
        noise in 0.05_f32..1.5,
        seed in 1_u64..u64::MAX,
        threshold in -0.5_f64..0.99,
        block in 1_usize..40,
    ) {
        let vectors = blobs(groups, per, noise, seed);
        let ids = ids(groups * per);
        let request = Request { ids: &ids, vectors: &vectors, dim: DIM, min_raw_cosine: threshold };
        let reply = cluster_complete(&request, &Options::default(), &mut BlockedGram::new(block)).unwrap();
        let (labels, _) = dense(&vectors, DIM, threshold);
        prop_assert_eq!(reply.labels, labels);
    }
}

#[test]
fn the_request_order_does_not_change_the_reply() {
    let vectors = blobs(5, 8, 0.7, 11);
    let ids = ids(40);
    let base = run(&ids, &vectors, 0.6);
    let permutation: Vec<usize> = (0..40).map(|i| (i * 17 + 5) % 40).collect();
    let shuffled_ids: Vec<Vec<u8>> = permutation.iter().map(|&i| ids[i].clone()).collect();
    let shuffled: Vec<f32> = permutation
        .iter()
        .flat_map(|&i| vectors[i * DIM..(i + 1) * DIM].to_vec())
        .collect();
    let reply = run(&shuffled_ids, &shuffled, 0.6);
    for (slot, &original) in permutation.iter().enumerate() {
        assert_eq!(reply.labels[slot], base.labels[original]);
    }
    assert_eq!(reply.clusters, base.clusters);
    assert_eq!(reply.diagnostics, base.diagnostics);
}

#[test]
fn labels_are_numbered_by_the_smallest_id() {
    // Row order is the reverse of id order; two clusters, {a, c} and {b}.
    let ids = vec![b"c".to_vec(), b"b".to_vec(), b"a".to_vec()];
    let vectors = [1.0, 0.0, 0.0, 1.0, 1.0, 0.1];
    let request = Request {
        ids: &ids,
        vectors: &vectors,
        dim: 2,
        min_raw_cosine: 0.9,
    };
    let reply =
        cluster_complete(&request, &Options::default(), &mut BlockedGram::default()).unwrap();
    assert_eq!(reply.labels, [0, 1, 0]);
    assert_eq!(reply.clusters.len(), 2);
    assert_eq!(reply.clusters[0].size, 2);
    assert_eq!(reply.clusters[1].size, 1);
}

#[test]
fn zero_and_nan_vectors_become_flagged_singletons() {
    let ids = ids(5);
    let mut vectors = vec![1.0, 0.0, 1.0, 0.01];
    vectors.extend([0.0, 0.0, f32::NAN, 1.0, 1.0, 0.02]);
    let request = Request {
        ids: &ids,
        vectors: &vectors,
        dim: 2,
        min_raw_cosine: 0.9,
    };
    let reply =
        cluster_complete(&request, &Options::default(), &mut BlockedGram::default()).unwrap();
    assert_eq!(reply.invalid_rows, [2, 3]);
    assert_eq!(reply.labels, [0, 0, 1, 2, 0]);
    assert_eq!(reply.diagnostics.invalid, 2);
    assert_eq!(reply.clusters[1].size, 1);
    assert_eq!(reply.clusters[1].min_cosine, 1.0);
}

#[test]
fn geometry_reports_the_tightest_pair_and_the_centroid_cosine() {
    let ids = ids(3);
    let vectors = [1.0, 0.0, 0.8, 0.6, 0.6, 0.8];
    let request = Request {
        ids: &ids,
        vectors: &vectors,
        dim: 2,
        min_raw_cosine: 0.5,
    };
    let reply =
        cluster_complete(&request, &Options::default(), &mut BlockedGram::default()).unwrap();
    assert_eq!(reply.labels, [0, 0, 0]);
    let g = &reply.clusters[0];
    assert!((g.min_cosine - 0.6).abs() < 1e-6, "{}", g.min_cosine);
    assert!(g.mean_cosine_to_centroid > 0.9 && g.mean_cosine_to_centroid < 1.0);
}

#[test]
fn malformed_requests_are_refused_by_name() {
    let one = [b"a".to_vec()];
    let two = [b"a".to_vec(), b"a".to_vec()];
    let v = [1.0, 0.0];
    let call = |ids: &[Vec<u8>], vectors: &[f32], dim, t, options: Options| {
        let request = Request {
            ids,
            vectors,
            dim,
            min_raw_cosine: t,
        };
        cluster_complete(&request, &options, &mut BlockedGram::default()).map(|r| r.labels)
    };
    let opt = Options::default();
    assert_eq!(call(&one, &v, 0, 0.5, opt), Err(ClusterError::ZeroDim));
    assert_eq!(call(&one, &v, 2, 1.5, opt), Err(ClusterError::Threshold));
    assert_eq!(
        call(&one, &v, 2, f64::NAN, opt),
        Err(ClusterError::Threshold)
    );
    assert!(matches!(
        call(&one, &v, 3, 0.5, opt),
        Err(ClusterError::VectorLength { .. })
    ));
    assert_eq!(
        call(&two, &[1.0, 0.0, 1.0, 0.0], 2, 0.5, opt),
        Err(ClusterError::DuplicateId {
            first: 0,
            second: 1
        })
    );
    let tiny = Options {
        max_vectors: 1,
        max_component: 8,
    };
    assert_eq!(
        call(&two, &[1.0, 0.0, 1.0, 0.0], 2, 0.5, tiny),
        Err(ClusterError::TooManyVectors { got: 2, max: 1 })
    );
}

#[test]
fn a_component_over_the_bound_is_refused() {
    let vectors = blobs(1, 6, 0.01, 3);
    let ids = ids(6);
    let request = Request {
        ids: &ids,
        vectors: &vectors,
        dim: DIM,
        min_raw_cosine: 0.5,
    };
    let options = Options {
        max_vectors: 100,
        max_component: 5,
    };
    assert_eq!(
        cluster_complete(&request, &options, &mut BlockedGram::default()).map(|r| r.labels),
        Err(ClusterError::ComponentTooLarge { size: 6, max: 5 })
    );
}

#[test]
fn an_empty_request_has_an_empty_reply() {
    let reply = run(&[], &[], 0.5);
    assert!(reply.labels.is_empty() && reply.clusters.is_empty());
}
