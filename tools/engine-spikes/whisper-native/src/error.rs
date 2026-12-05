//! The crate's error type

use std::path::PathBuf;

/// Everything the host side of the spike can fail with
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// A file could not be read or written
    #[error("{path}: {source}")]
    Io {
        /// The file
        path: PathBuf,
        /// The cause
        source: std::io::Error,
    },
    /// A JSON file did not parse into the expected shape
    #[error("{path}: {source}")]
    Json {
        /// The file
        path: PathBuf,
        /// The cause
        source: serde_json::Error,
    },
    /// A checkpoint, config or manifest holds values the engine does not support
    #[error("{0}")]
    Invalid(String),
    /// A safetensors file could not be read or written
    #[error("safetensors: {0}")]
    Safetensors(#[from] safetensors::SafeTensorError),
    /// The tokenizer failed
    #[error("tokenizer: {0}")]
    Tokenizer(String),
    /// The driver, cuBLASLt or cudakit failed
    #[error("cuda: {0}")]
    Gpu(String),
    /// A file's SHA-256 differs from the manifest's
    #[error("{path}: sha256 {actual}, manifest says {expected}")]
    Checksum {
        /// The file
        path: PathBuf,
        /// The manifest's hash
        expected: String,
        /// The file's hash
        actual: String,
    },
}

#[cfg(feature = "cuda")]
impl From<cudakit::Error> for Error {
    fn from(e: cudakit::Error) -> Self {
        Self::Gpu(e.to_string())
    }
}

/// Shorthand for this crate's results
pub type Result<T> = std::result::Result<T, Error>;

impl Error {
    /// An [`Error::Invalid`] from anything printable
    pub fn invalid(message: impl Into<String>) -> Self {
        Self::Invalid(message.into())
    }

    /// An [`Error::Io`] for `path`
    pub fn io(path: impl Into<PathBuf>, source: std::io::Error) -> Self {
        Self::Io {
            path: path.into(),
            source,
        }
    }
}

/// Reads and parses a JSON file
///
/// # Errors
///
/// [`Error::Io`] when the file cannot be read, [`Error::Json`] when it does not parse as `T`
pub fn read_json<T: serde::de::DeserializeOwned>(path: &std::path::Path) -> Result<T> {
    let bytes = std::fs::read(path).map_err(|e| Error::io(path, e))?;
    serde_json::from_slice(&bytes).map_err(|source| Error::Json {
        path: path.to_path_buf(),
        source,
    })
}
