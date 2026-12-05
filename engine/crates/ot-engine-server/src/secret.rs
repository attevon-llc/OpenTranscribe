//! The deployment's internal secret: read once from `auth.internal_secret_file`, compared in
//! constant time, never logged and never taken from an environment variable (wave-1 plan §5.4,
//! security plan §1.2 T4).
//!
//! Callers send `authorization: Bearer <secret>`. The comparison uses `subtle::ConstantTimeEq`,
//! so the time it takes does not depend on how many leading bytes matched.

use std::fmt;
use std::path::Path;
use std::sync::Arc;

use subtle::ConstantTimeEq;

/// The header the secret travels in.
pub const AUTHORIZATION: &str = "authorization";
const BEARER: &[u8] = b"Bearer ";

/// Why the secret file could not be used. Never carries the file's content.
#[derive(Debug, thiserror::Error)]
pub enum SecretError {
    /// The file could not be read.
    #[error("cannot read the internal secret file {path}: {source}")]
    Read {
        /// The configured path.
        path: String,
        /// The I/O error.
        source: std::io::Error,
    },
    /// The file is empty (after trimming the trailing newline).
    #[error("the internal secret file {path} is empty")]
    Empty {
        /// The configured path.
        path: String,
    },
}

/// The shared secret. Its `Debug` output is redacted.
#[derive(Clone)]
pub struct Secret {
    expected: Arc<[u8]>,
}

impl fmt::Debug for Secret {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Secret(<redacted>)")
    }
}

impl Secret {
    /// Reads the secret from `path` (off the async workers). Surrounding whitespace, such as
    /// the newline a generator writes, is not part of the secret.
    ///
    /// # Errors
    ///
    /// [`SecretError`] when the file cannot be read or is empty.
    pub async fn read(path: &Path) -> Result<Self, SecretError> {
        let shown = path.display().to_string();
        let bytes = tokio::fs::read(path)
            .await
            .map_err(|source| SecretError::Read {
                path: shown.clone(),
                source,
            })?;
        Self::from_bytes(&bytes).ok_or(SecretError::Empty { path: shown })
    }

    /// A secret from raw bytes (trimmed); `None` when nothing is left.
    #[must_use]
    pub fn from_bytes(bytes: &[u8]) -> Option<Self> {
        let trimmed = bytes.trim_ascii();
        if trimmed.is_empty() {
            return None;
        }
        let mut expected = Vec::with_capacity(BEARER.len() + trimmed.len());
        expected.extend_from_slice(BEARER);
        expected.extend_from_slice(trimmed);
        Some(Self {
            expected: expected.into(),
        })
    }

    /// True when `header` is exactly `Bearer <secret>`, compared in constant time.
    #[must_use]
    pub fn accepts(&self, header: Option<&[u8]>) -> bool {
        header.is_some_and(|h| bool::from(h.ct_eq(&self.expected)))
    }

    /// The header value a client sends (for the healthcheck and tests).
    #[must_use]
    pub fn header_value(&self) -> &[u8] {
        &self.expected
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_only_the_exact_bearer_value() {
        let s = Secret::from_bytes(b"  s3cret\n").unwrap();
        assert!(s.accepts(Some(b"Bearer s3cret")));
        assert!(!s.accepts(Some(b"Bearer s3cre")));
        assert!(!s.accepts(Some(b"Bearer s3cret ")));
        assert!(!s.accepts(Some(b"bearer s3cret")));
        assert!(!s.accepts(Some(b"s3cret")));
        assert!(!s.accepts(None));
    }

    #[test]
    fn empty_is_refused_and_debug_is_redacted() {
        assert!(Secret::from_bytes(b" \n").is_none());
        let s = Secret::from_bytes(b"hunter2").unwrap();
        assert!(!format!("{s:?}").contains("hunter2"));
    }
}
