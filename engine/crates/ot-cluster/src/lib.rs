//! Cross-file speaker clustering on the CPU (`ot-cluster`, v0.8.0 lane RC-2).
//!
//! Plan: `docs/design/v080_rust_clustering_and_pull_in_plan.md` section A.3.2. This crate returns
//! the flat clusters that v0.7.0's `compute_similarity_groups` returns (unit-normalise, full
//! cosine matrix, `1 - cos`, scipy `linkage(method="complete")`, `fcluster(t = 1 - threshold,
//! criterion="distance")`), without the N x N matrix:
//!
//! - [`normalise`]: f64 norms; a zero or non-finite vector is a flagged singleton.
//! - [`condensed`]: the condensed-matrix index maths and the one distance rule, `1 - cos` in f32.
//! - [`components`]: a union-find fed by a [`components::PairSource`] with every pair at or under
//!   the cut. Every flat cluster of complete linkage is a clique of that graph, so it lies inside
//!   one connected component and each component can be clustered alone.
//! - [`gram`]: the blocked CPU pair source, with an f64 recheck inside a guard band.
//! - [`linkage`] and [`flat`]: `kodama`'s complete linkage and scipy's `distance` criterion.
//! - [`geometry`]: per-cluster size, tightest pair and mean cosine to the centroid.
//! - [`cluster`]: the whole call, [`cluster_complete`].
//!
//! Nothing here logs, stores or returns a vector.

#![forbid(unsafe_code)]

pub mod cluster;
pub mod components;
pub mod condensed;
mod error;
pub mod flat;
pub mod geometry;
pub mod gram;
pub mod linkage;
pub mod normalise;

pub use cluster::{Diagnostics, Options, Reply, Request, cluster_complete};
pub use error::ClusterError;
pub use geometry::ClusterGeometry;
