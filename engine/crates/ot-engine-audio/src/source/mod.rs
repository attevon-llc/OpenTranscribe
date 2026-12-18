//! Where the bytes of a recording come from.
//!
//! Three sources, one trait: an object in a store (`ObjectRangeSource`), a presigned URL
//! ([`PresignedUrlSource`]) and a file under the scratch root (`ScratchFileSource`). All of them
//! serve ranged reads and none of them reads a whole object into memory.

mod object;
mod presigned;
mod scratch;

use std::sync::atomic::{AtomicU64, Ordering};

use bytes::Bytes;

pub(crate) use object::ObjectRangeSource;
pub use object::{S3Config, s3_store};
pub use presigned::{HttpTimeouts, PresignedUrlSource};
pub(crate) use scratch::ScratchFileSource;

use crate::ssrf::SsrfError;

/// Why a ranged read failed.
#[derive(Debug, Clone, thiserror::Error)]
pub enum FetchError {
    /// The object or file does not exist.
    #[error("not found")]
    NotFound,
    /// The server answered with a status the source cannot use.
    #[error("unexpected HTTP status {0}")]
    Status(u16),
    /// The server redirected; redirects are never followed.
    #[error("redirects are refused")]
    Redirect,
    /// The server ignored the `Range` header or sent a range we did not ask for.
    #[error("the server did not honour the range request")]
    RangeNotHonoured,
    /// The request or its connection timed out.
    #[error("timed out")]
    Timeout,
    /// The URL or the address it resolved to is not allowed.
    #[error(transparent)]
    Ssrf(#[from] SsrfError),
    /// The path is outside the scratch root or crosses a symlink.
    #[error("path escapes the scratch root")]
    PathEscape,
    /// The session fetched more than a small multiple of the object's size (a hostile or broken
    /// child seeking back and forth would otherwise make the engine download without end).
    #[error("fetch budget exhausted")]
    BudgetExceeded,
    /// A transport or I/O failure that is not one of the cases above.
    #[error("transport: {0}")]
    Transport(String),
}

/// Random-access reads over one recording.
///
/// Implementations are cheap to share (`Arc<dyn MediaSource>`), carry their own timeouts and
/// bounded retries, and return fewer bytes than asked only at the end of the object.
#[async_trait::async_trait]
pub trait MediaSource: Send + Sync {
    /// Size in bytes, when known.
    fn len(&self) -> Option<u64>;

    /// Whether the source is known to be empty.
    fn is_empty(&self) -> bool {
        self.len() == Some(0)
    }

    /// Up to `len` bytes starting at `offset`; empty at or past the end.
    ///
    /// # Errors
    /// [`FetchError`] when the bytes cannot be read.
    async fn read_at(&self, offset: u64, len: u32) -> Result<Bytes, FetchError>;
}

/// Bytes a source has delivered, for `ot_engine_decode_read_bytes_total`.
#[derive(Debug, Default)]
pub struct ByteCounter(AtomicU64);

impl ByteCounter {
    /// Adds `n` bytes.
    pub(crate) fn add(&self, n: usize) {
        self.0.fetch_add(n as u64, Ordering::Relaxed);
    }

    /// The total so far.
    pub(crate) fn total(&self) -> u64 {
        self.0.load(Ordering::Relaxed)
    }
}

/// Clamps a read to the object size; `None` when nothing is left to read.
fn clamp_range(offset: u64, len: u32, size: u64) -> Option<std::ops::Range<u64>> {
    if len == 0 || offset >= size {
        return None;
    }
    Some(offset..offset.saturating_add(u64::from(len)).min(size))
}
