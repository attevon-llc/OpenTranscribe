//! The whole call: validate, order by id, normalise, find components, cluster each, label.

use crate::ClusterError;
use crate::components::{Components, Cut, PairSource};
use crate::condensed::{condensed_distances, condensed_len};
use crate::flat::flat_cut;
use crate::geometry::{self, ClusterGeometry};
use crate::linkage::complete;
use crate::normalise::Normalised;

/// One clustering call.
#[derive(Debug, Clone, Copy)]
pub struct Request<'a> {
    /// Opaque, unique row ids; the reply's numbering follows their byte order, not the row order.
    pub ids: &'a [Vec<u8>],
    /// `ids.len() * dim` floats, row-major.
    pub vectors: &'a [f32],
    /// Floats per row.
    pub dim: usize,
    /// Raw cosine at or above which two rows may share a cluster (v0.7.0's `threshold`).
    pub min_raw_cosine: f64,
}

/// Bounds of a call.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Options {
    /// Most rows a call may hold.
    pub max_vectors: usize,
    /// Largest connected component, whose condensed f32 matrix is `size (size - 1) / 2` entries.
    pub max_component: usize,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            max_vectors: 1_000_000,
            max_component: 32_768,
        }
    }
}

/// What the call did, for the engine's metrics.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Diagnostics {
    /// Rows in the request.
    pub vectors: usize,
    /// Rows that were not usable vectors (zero or non-finite), each its own cluster.
    pub invalid: usize,
    /// Connected components of the usable rows, singletons included.
    pub components: usize,
    /// Size of the largest component.
    pub largest_component: usize,
    /// Pairs the guard band sent to the f64 recheck.
    pub band_pairs: u64,
}

/// The answer.
#[derive(Debug, Clone, PartialEq)]
pub struct Reply {
    /// Label of each request row, in request order, numbered `0..` by each cluster's smallest id.
    pub labels: Vec<u32>,
    /// One entry per label, in label order.
    pub clusters: Vec<ClusterGeometry>,
    /// Request rows that were not usable vectors, ascending.
    pub invalid_rows: Vec<usize>,
    /// Counters of the call.
    pub diagnostics: Diagnostics,
}

fn validate(request: &Request<'_>, options: &Options) -> Result<(), ClusterError> {
    let n = request.ids.len();
    if request.dim == 0 {
        return Err(ClusterError::ZeroDim);
    }
    let t = request.min_raw_cosine;
    if !t.is_finite() || !(-1.0..=1.0).contains(&t) {
        return Err(ClusterError::Threshold);
    }
    if n > options.max_vectors {
        return Err(ClusterError::TooManyVectors {
            got: n,
            max: options.max_vectors,
        });
    }
    let expected = n.checked_mul(request.dim);
    if expected != Some(request.vectors.len()) {
        return Err(ClusterError::VectorLength {
            ids: n,
            dim: request.dim,
            expected: expected.unwrap_or(usize::MAX),
            got: request.vectors.len(),
        });
    }
    Ok(())
}

/// Request rows in ascending id order; refuses a repeated id.
fn by_id(ids: &[Vec<u8>]) -> Result<Vec<usize>, ClusterError> {
    let mut order: Vec<usize> = (0..ids.len()).collect();
    order.sort_unstable_by(|&a, &b| ids[a].cmp(&ids[b]));
    for pair in order.windows(2) {
        if ids[pair[0]] == ids[pair[1]] {
            let (first, second) = (pair[0].min(pair[1]), pair[0].max(pair[1]));
            return Err(ClusterError::DuplicateId { first, second });
        }
    }
    Ok(order)
}

/// One flat cluster, in kept-row indexes of the sorted order.
struct Found {
    members: Vec<usize>,
    max_height: f32,
}

fn cluster_component(
    rows: &Normalised<'_>,
    members: &[usize],
    cut: Cut,
    max_component: usize,
) -> Result<Vec<Found>, ClusterError> {
    let n = members.len();
    if n > max_component || condensed_len(n).is_none() {
        return Err(ClusterError::ComponentTooLarge {
            size: n,
            max: max_component,
        });
    }
    let mut distances = condensed_distances(rows, members);
    let dendrogram = complete(&mut distances, n);
    let flat = flat_cut(&dendrogram, cut.max_distance)?;
    let mut found: Vec<Found> = flat
        .max_height
        .iter()
        .map(|&max_height| Found {
            members: Vec::new(),
            max_height,
        })
        .collect();
    for (position, &cluster) in flat.labels.iter().enumerate() {
        found[cluster as usize].members.push(members[position]);
    }
    Ok(found)
}

/// Clusters `request` by complete linkage at `request.min_raw_cosine`, the way v0.7.0's
/// `compute_similarity_groups` does, using `source` to find the pairs.
///
/// The result is a function of the ids and vectors alone: row order, block size and thread count
/// do not change it. Rows with equal pairwise distances are resolved by `kodama`'s fixed rule on
/// id-sorted input.
///
/// # Errors
///
/// A [`ClusterError`] for a malformed request, a repeated id, a call over `options`, or a source
/// that fails.
pub fn cluster_complete(
    request: &Request<'_>,
    options: &Options,
    source: &mut impl PairSource,
) -> Result<Reply, ClusterError> {
    validate(request, options)?;
    let order = by_id(request.ids)?;
    let (rows, dropped) = Normalised::new(request.vectors, request.dim, &order);
    let cut = Cut::new(request.min_raw_cosine);

    let mut graph = Components::new(rows.len());
    let stats = source.edges(&rows, cut, &mut graph)?;
    let groups = graph.groups();

    // `position[k]` is the place in id order of kept row `k`.
    let dropped_set: std::collections::BTreeSet<usize> = dropped.iter().copied().collect();
    let position: Vec<usize> = (0..order.len())
        .filter(|p| !dropped_set.contains(p))
        .collect();

    let mut clusters_by_first: Vec<(usize, Vec<usize>, f32)> = Vec::new();
    for group in &groups {
        if let [only] = group.as_slice() {
            clusters_by_first.push((position[*only], vec![*only], 0.0));
        } else {
            for found in cluster_component(&rows, group, cut, options.max_component)? {
                let first = found.members.iter().map(|&k| position[k]).min();
                clusters_by_first.push((
                    first.unwrap_or(usize::MAX),
                    found.members,
                    found.max_height,
                ));
            }
        }
    }
    for &p in &dropped {
        clusters_by_first.push((p, Vec::new(), 0.0));
    }
    // Label = rank of the cluster's smallest id.
    clusters_by_first.sort_unstable_by_key(|(first, ..)| *first);

    let mut labels = vec![0_u32; request.ids.len()];
    let mut clusters = Vec::with_capacity(clusters_by_first.len());
    for (label, (first, members, max_height)) in clusters_by_first.into_iter().enumerate() {
        let label =
            u32::try_from(label).map_err(|_| ClusterError::Internal("too many clusters"))?;
        if members.is_empty() {
            labels[order[first]] = label;
            clusters.push(geometry::singleton(label));
            continue;
        }
        for &k in &members {
            labels[rows.request_row(k)] = label;
        }
        clusters.push(if members.len() == 1 {
            geometry::singleton(label)
        } else {
            geometry::of_members(label, &rows, &members, max_height)
        });
    }
    let mut invalid_rows: Vec<usize> = dropped.iter().map(|&p| order[p]).collect();
    invalid_rows.sort_unstable();
    Ok(Reply {
        labels,
        clusters,
        diagnostics: Diagnostics {
            vectors: request.ids.len(),
            invalid: invalid_rows.len(),
            components: groups.len(),
            largest_component: groups.iter().map(Vec::len).max().unwrap_or(0),
            band_pairs: stats.band_pairs,
        },
        invalid_rows,
    })
}
