//! The profile table: which file serves which card, and automatic selection from NVML facts.

use crate::error::ConfigError;

/// What the engine knows about the card, passed in by `ot-engine-gpu` (this crate has no NVML).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GpuFacts {
    /// The NVML device name, e.g. `NVIDIA GeForce RTX 3080 Ti`.
    pub name: String,
    /// Total device memory, MB.
    pub total_mb: u64,
}

/// One row of the table.
struct Row {
    name: &'static str,
    text: &'static str,
    /// Lower-case substrings of the device name; one must match. Empty for `cpu`.
    name_patterns: &'static [&'static str],
    /// Inclusive range of total memory, MB. NVML reports a little under the nominal size.
    total_mb: (u64, u64),
}

macro_rules! profile_file {
    ($name:literal) => {
        include_str!(concat!("../../../config/profiles/", $name, ".toml"))
    };
}

const CPU: &str = "cpu";

const TABLE: &[Row] = &[
    Row {
        name: "rtx3080ti-12g",
        text: profile_file!("rtx3080ti-12g"),
        name_patterns: &["3080 ti"],
        total_mb: (11_000, 13_000),
    },
    Row {
        name: "a6000-48g",
        text: profile_file!("a6000-48g"),
        name_patterns: &["rtx a6000"],
        total_mb: (46_000, 50_000),
    },
    Row {
        name: "l4-24g",
        text: profile_file!("l4-24g"),
        name_patterns: &["nvidia l4"],
        total_mb: (22_000, 24_600),
    },
    Row {
        name: "a10g-24g",
        text: profile_file!("a10g-24g"),
        name_patterns: &["a10g"],
        total_mb: (22_000, 24_600),
    },
    Row {
        name: "t4-16g",
        text: profile_file!("t4-16g"),
        name_patterns: &["tesla t4", "nvidia t4"],
        total_mb: (14_500, 16_500),
    },
    Row {
        name: CPU,
        text: profile_file!("cpu"),
        name_patterns: &[],
        total_mb: (0, 0),
    },
];

/// The shipped profile names.
#[must_use]
pub fn known_profiles() -> Vec<&'static str> {
    TABLE.iter().map(|r| r.name).collect()
}

/// The TOML text of a shipped profile.
#[must_use]
pub fn profile_text(name: &str) -> Option<&'static str> {
    TABLE.iter().find(|r| r.name == name).map(|r| r.text)
}

fn unknown_profile(name: &str) -> ConfigError {
    ConfigError::Profile(format!(
        "gpu.profile `{name}` is not a shipped profile; known profiles: {}",
        known_profiles().join(", ")
    ))
}

/// Resolve `gpu.profile`: an explicit name wins, `auto` matches the card, no card means `cpu`.
///
/// # Errors
/// An unknown explicit name, or a card that matches no row. Both list the known profiles and
/// say how to name one explicitly.
pub fn resolve(requested: &str, facts: Option<&GpuFacts>) -> Result<&'static str, ConfigError> {
    if requested != "auto" {
        return TABLE
            .iter()
            .find(|r| r.name == requested)
            .map(|r| r.name)
            .ok_or_else(|| unknown_profile(requested));
    }
    let Some(card) = facts else { return Ok(CPU) };
    let lower = card.name.to_lowercase();
    TABLE
        .iter()
        .find(|r| {
            r.name_patterns.iter().any(|p| lower.contains(p))
                && (r.total_mb.0..=r.total_mb.1).contains(&card.total_mb)
        })
        .map(|r| r.name)
        .ok_or_else(|| {
            ConfigError::Profile(format!(
                "no profile matches the card `{}` with {} MB; name one explicitly with \
                 gpu.profile (or OT_ENGINE__GPU__PROFILE); known profiles: {}",
                card.name,
                card.total_mb,
                known_profiles().join(", ")
            ))
        })
}
