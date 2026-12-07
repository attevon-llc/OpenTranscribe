//! How the source reaches the child: a pipe the engine feeds, or a capped scratch copy.
//!
//! Every container that reads front to back (WAV, MP3, FLAC, Ogg, Matroska/WebM, fragmented MP4,
//! MP4 with `moov` first) streams through stdin, so decoding starts with the first bytes. An
//! ISO-BMFF file (MP4/MOV/M4A) whose `moov` box comes after its `mdat` cannot be demuxed from a
//! pipe, so it is copied to a size-capped file under the input spool directory and the child reads
//! that file (plan §3.11.2, design (b)). The decision walks the top-level box headers with ranged
//! reads: a few small reads, never the media.

use std::path::Path;
use std::sync::Arc;

use bytes::Bytes;
use tokio::io::AsyncWriteExt as _;
use tokio::process::ChildStdin;

use crate::source::{FetchError, MediaSource};

/// Top-level boxes walked at most before the scan gives up (and streams).
const MAX_BOXES: usize = 1024;

async fn read_exact(
    source: &dyn MediaSource,
    offset: u64,
    len: u32,
) -> Result<Option<Bytes>, FetchError> {
    let bytes = source.read_at(offset, len).await?;
    Ok((bytes.len() == len as usize).then_some(bytes))
}

/// Whether `source` is an ISO-BMFF file whose `moov` box follows its `mdat` box (it then needs a
/// seekable copy). Anything that is not ISO-BMFF, or whose boxes do not parse, streams: the
/// decoder judges it.
///
/// # Errors
/// [`FetchError`] when a header cannot be read.
pub async fn needs_seeking(source: &dyn MediaSource) -> Result<bool, FetchError> {
    let Some(first) = read_exact(source, 0, 12).await? else {
        return Ok(false);
    };
    if &first[4..8] != b"ftyp" {
        return Ok(false);
    }
    let size = source.len().unwrap_or(u64::MAX);
    let mut offset = 0u64;
    for _ in 0..MAX_BOXES {
        if offset >= size {
            return Ok(false);
        }
        let Some(head) = read_exact(source, offset, 16)
            .await?
            .or(read_exact(source, offset, 8).await?)
        else {
            return Ok(false);
        };
        let size32 = u64::from(u32::from_be_bytes([head[0], head[1], head[2], head[3]]));
        let kind = &head[4..8];
        match kind {
            b"moov" => return Ok(false),
            b"mdat" => return Ok(true),
            _ => {}
        }
        let box_len = match size32 {
            0 => return Ok(false),
            1 if head.len() >= 16 => {
                let mut wide = [0u8; 8];
                wide.copy_from_slice(&head[8..16]);
                u64::from_be_bytes(wide)
            }
            n => n,
        };
        if box_len < 8 {
            return Ok(false);
        }
        offset = offset.saturating_add(box_len);
    }
    Ok(false)
}

/// Why the input could not be prepared.
#[derive(Debug, thiserror::Error)]
pub enum InputError {
    /// Reading the source failed.
    #[error("source: {0}")]
    Source(#[from] FetchError),
    /// The source is larger than `decode.input_spool_max_mib`.
    #[error("the source exceeds the input spool cap")]
    TooLarge,
    /// Writing the copy failed.
    #[error("input spool: {0}")]
    Io(#[from] std::io::Error),
}

/// Copies `source` to a new file in `dir`, refusing a source larger than `max_bytes`. The file
/// is removed when the returned handle drops.
///
/// # Errors
/// [`InputError`].
pub async fn spool(
    source: &dyn MediaSource,
    dir: &Path,
    max_bytes: u64,
    chunk: u32,
) -> Result<tempfile::NamedTempFile, InputError> {
    let size = source
        .len()
        .ok_or_else(|| FetchError::Transport("the source has no known size".into()))?;
    if size > max_bytes {
        return Err(InputError::TooLarge);
    }
    let dir = dir.to_owned();
    let file = tokio::task::spawn_blocking(move || {
        std::fs::create_dir_all(&dir)?;
        tempfile::Builder::new().prefix("input-").tempfile_in(&dir)
    })
    .await
    .map_err(|e| std::io::Error::other(e.to_string()))??;
    let mut out = tokio::fs::File::from_std(file.reopen()?);
    let mut offset = 0u64;
    while offset < size {
        let bytes = source.read_at(offset, chunk).await?;
        if bytes.is_empty() {
            return Err(FetchError::Transport("the source ended early".into()).into());
        }
        out.write_all(&bytes).await?;
        offset += bytes.len() as u64;
    }
    out.flush().await?;
    Ok(file)
}

/// Feeds `source` to the child's stdin in `chunk`-sized reads, then closes it. A child that
/// stops reading (it finished, or failed) ends the feed without an error.
///
/// # Errors
/// [`FetchError`] when the source cannot be read; stdin is closed and the child sees EOF.
pub async fn feed(
    source: Arc<dyn MediaSource>,
    mut stdin: ChildStdin,
    chunk: u32,
) -> Result<(), FetchError> {
    let mut offset = 0u64;
    loop {
        let bytes = source.read_at(offset, chunk).await?;
        if bytes.is_empty() {
            return Ok(());
        }
        offset += bytes.len() as u64;
        if stdin.write_all(&bytes).await.is_err() {
            return Ok(());
        }
    }
}
