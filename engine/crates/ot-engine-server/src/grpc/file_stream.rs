//! A produced file, streamed to the caller in chunks of at most `server.result_chunk_bytes`.
//!
//! The last element carries the size and the SHA-256 of what was sent, so the caller can check
//! what arrived. The file is removed when the stream ends or is dropped (its path owns it).

use std::pin::Pin;

use futures_util::Stream;
use ot_engine_proto::v1 as pb;
use sha2::{Digest as _, Sha256};
use tokio::io::AsyncReadExt as _;
use tonic::Status;

/// A response type's two shapes: a chunk of data and the closing totals.
pub(crate) trait Chunked {
    /// The next bytes of the file.
    fn data(bytes: Vec<u8>) -> Self;
    /// The last element: the whole file's size and hex SHA-256.
    fn last(bytes: u64, sha256: String) -> Self;
}

impl Chunked for pb::RenderResponse {
    fn data(bytes: Vec<u8>) -> Self {
        Self {
            data: bytes,
            ..Self::default()
        }
    }

    fn last(bytes: u64, sha256: String) -> Self {
        Self {
            last: true,
            bytes,
            sha256,
            ..Self::default()
        }
    }
}

impl Chunked for pb::RedactResponse {
    fn data(bytes: Vec<u8>) -> Self {
        Self {
            data: bytes,
            ..Self::default()
        }
    }

    fn last(bytes: u64, sha256: String) -> Self {
        Self {
            last: true,
            bytes,
            sha256,
            ..Self::default()
        }
    }
}

impl Chunked for pb::StitchResponse {
    fn data(bytes: Vec<u8>) -> Self {
        Self {
            data: bytes,
            ..Self::default()
        }
    }

    fn last(bytes: u64, sha256: String) -> Self {
        Self {
            last: true,
            bytes,
            sha256,
            ..Self::default()
        }
    }
}

/// The stream a streaming RPC returns.
pub(crate) type FileStream<R> = Pin<Box<dyn Stream<Item = Result<R, Status>> + Send>>;

struct State<P> {
    path: P,
    file: Option<tokio::fs::File>,
    hasher: Sha256,
    total: u64,
    done: bool,
}

/// Streams the file at `path` (`what` names it in an error).
pub(crate) fn file_stream<P, R>(path: P, chunk_bytes: usize, what: &'static str) -> FileStream<R>
where
    P: AsRef<std::path::Path> + Send + Sync + 'static,
    R: Chunked + Send + 'static,
{
    let state = State {
        path,
        file: None,
        hasher: Sha256::new(),
        total: 0,
        done: false,
    };
    Box::pin(futures_util::stream::unfold(
        state,
        move |mut s| async move {
            if s.done {
                return None;
            }
            if s.file.is_none() {
                match tokio::fs::File::open(&s.path).await {
                    Ok(f) => s.file = Some(f),
                    Err(e) => {
                        s.done = true;
                        return Some((Err(Status::internal(format!("{what}: {e}"))), s));
                    }
                }
            }
            let mut buf = vec![0u8; chunk_bytes];
            let read = match s.file.as_mut() {
                Some(f) => f.read(&mut buf).await,
                None => Ok(0),
            };
            match read {
                Ok(0) => {
                    s.done = true;
                    let hash = std::mem::take(&mut s.hasher).finalize();
                    let hex = base16ct::lower::encode_string(&hash);
                    let last = R::last(s.total, hex);
                    Some((Ok(last), s))
                }
                Ok(n) => {
                    buf.truncate(n);
                    s.hasher.update(&buf);
                    s.total += n as u64;
                    Some((Ok(R::data(buf)), s))
                }
                Err(e) => {
                    s.done = true;
                    Some((Err(Status::internal(format!("{what}: {e}"))), s))
                }
            }
        },
    ))
}
