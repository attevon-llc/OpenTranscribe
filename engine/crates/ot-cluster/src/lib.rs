//! Cross-file speaker clustering on the CPU (`ot-cluster`, v0.8.0 lane RC-2).
//!
//! Plan: `docs/design/v080_rust_clustering_and_pull_in_plan.md` section A.3.2. This crate returns
//! the flat clusters that v0.7.0's `compute_similarity_groups` returns (unit-normalise, full
//! cosine matrix, `1 - cos`, scipy `linkage(method="complete")`, `fcluster(t = 1 - threshold,
//! criterion="distance")`), without the N x N matrix:
//!
//! - [`normalise`]: f64 norms; a zero or non-finite vector is a flagged singleton.
//! - [`condensed`]: the condensed-matrix index maths and the one distance rule, `1 - cos` in f32.
//! - [`linkage`] and [`flat`]: `kodama`'s complete linkage and scipy's `distance` criterion.
//!
//! Nothing here logs, stores or returns a vector.

#![forbid(unsafe_code)]

pub mod condensed;
mod error;
pub mod flat;
pub mod linkage;
pub mod normalise;

pub use error::ClusterError;
