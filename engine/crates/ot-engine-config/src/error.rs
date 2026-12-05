//! Errors of the configuration crate. Every one names the key path, the value and the layer.

use std::fmt;

/// One problem with one key.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Issue {
    /// Dotted key path, e.g. `gpu.headroom_mb`.
    pub key_path: String,
    /// The offending value as text; empty when the key is missing or unknown.
    pub value: String,
    /// The layer the value came from (`built-in defaults`, a file path, an environment variable).
    pub layer: String,
    /// What is wrong and, where useful, what to do.
    pub message: String,
}

impl fmt::Display for Issue {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.key_path, self.message)?;
        if !self.value.is_empty() {
            write!(f, " (value `{}`)", self.value)?;
        }
        write!(f, " [from {}]", self.layer)
    }
}

/// Why a configuration did not load or validate.
#[derive(Debug, thiserror::Error)]
pub enum ConfigError {
    /// A file could not be read.
    #[error("cannot read {path}: {source}")]
    Io {
        /// The file.
        path: String,
        /// The operating-system error.
        #[source]
        source: std::io::Error,
    },
    /// One or more keys are wrong (syntax, unknown key, wrong type, out of range, over budget).
    #[error("{}", join_issues(.0))]
    Invalid(Vec<Issue>),
    /// The GPU profile could not be chosen.
    #[error("{0}")]
    Profile(String),
}

impl ConfigError {
    /// The per-key problems, empty for errors that are not about one key.
    #[must_use]
    pub fn issues(&self) -> &[Issue] {
        match self {
            Self::Invalid(issues) => issues,
            Self::Io { .. } | Self::Profile(_) => &[],
        }
    }
}

fn join_issues(issues: &[Issue]) -> String {
    issues
        .iter()
        .map(ToString::to_string)
        .collect::<Vec<_>>()
        .join("\n")
}
