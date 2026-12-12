//! TOML schema, layered loading and validation of the engine configuration; pure.
//!
//! The crate has no
//! NVML, CUDA, tokio or network dependency: the card is passed in as [`GpuFacts`].
//!
//! Layers, lowest first: built-in `defaults.toml`, the GPU profile, the shipped classes
//! `gpu.classes` names, the operator file, the `OT_ENGINE__<SECTION>__<KEY>` environment. A key that waits for a measurement row is
//! written `{ pending = "<row>" }` and reported by `config check` instead of being guessed.

#![forbid(unsafe_code)]

mod classes;
mod derived;
mod env;
mod error;
mod fleet_schema;
mod hash;
mod layer;
mod lease;
mod live_schema;
mod load;
mod mirror_schema;
mod models_schema;
mod pending;
mod profile;
mod resolvable;
mod schema;
mod validate;

pub use classes::{class_text, known_classes};
pub use derived::DerivedProfile;
pub use env::{EnvSource, MapEnv, PREFIX as ENV_PREFIX, ProcessEnv};
pub use error::{ConfigError, Issue};
pub use hash::{canonical, sha256};
pub use lease::{WhisperLease, WhisperLeaseSource, WhisperSizer};
pub use load::{
    DEFAULTS, LoadInputs, Loaded, built_in, check_file, check_file_with, load, load_with,
};
pub use pending::PendingField;
pub use profile::{GpuFacts, known_profiles, profile_text, resolve as resolve_profile};
pub use resolvable::Resolvable;
pub use schema::*;
pub use validate::{BudgetSummary, validate};

#[cfg(test)]
mod layer_tests;
