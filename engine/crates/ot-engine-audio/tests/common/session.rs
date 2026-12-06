//! Helpers of the session-level tests (`child_fake.rs`) that the ingest tests do not need.

#![expect(
    clippy::unwrap_used,
    reason = "shared test helpers assert by panicking"
)]

use std::time::Duration;

use bytes::Bytes;
use ot_engine_audio::decoder::{DecodeLimits, DecodeRequest, DecodeSession, PcmBlock};
use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::source::{FetchError, MediaSource};
use ot_engine_audio::spool::PcmFormat;

/// An object held in memory.
pub(crate) struct MemorySource(pub Vec<u8>);

#[async_trait::async_trait]
impl MediaSource for MemorySource {
    fn len(&self) -> Option<u64> {
        Some(self.0.len() as u64)
    }

    async fn read_at(&self, offset: u64, len: u32) -> Result<Bytes, FetchError> {
        let start = usize::try_from(offset).unwrap().min(self.0.len());
        let end = (start + len as usize).min(self.0.len());
        Ok(Bytes::copy_from_slice(&self.0[start..end]))
    }
}

/// Fails every read.
pub(crate) struct BrokenSource(pub u64);

#[async_trait::async_trait]
impl MediaSource for BrokenSource {
    fn len(&self) -> Option<u64> {
        Some(self.0)
    }

    async fn read_at(&self, _: u64, _: u32) -> Result<Bytes, FetchError> {
        Err(FetchError::Timeout)
    }
}

pub(crate) fn request(track: u32, max_samples: u64) -> DecodeRequest {
    DecodeRequest {
        audio_stream_index: track,
        declared_duration: None,
        limits: DecodeLimits {
            cpu_seconds: 30,
            address_space_mib: 1024,
            wall_clock: Duration::from_secs(60),
            max_samples,
        },
        spool_format: PcmFormat::S16,
    }
}

/// All blocks until the stream ends, and the error that ended it, if any.
pub(crate) async fn drain(session: &mut DecodeSession) -> (Vec<PcmBlock>, Option<DecodeError>) {
    let mut blocks = Vec::new();
    while let Some(item) = session.blocks.recv().await {
        match item {
            Ok(block) => blocks.push(block),
            Err(error) => return (blocks, Some(error)),
        }
    }
    (blocks, None)
}

/// An object that counts the reads made of it.
pub(crate) struct CountingSource {
    inner: MemorySource,
    reads: std::sync::atomic::AtomicUsize,
}

impl CountingSource {
    pub(crate) fn new(bytes: Vec<u8>) -> Self {
        Self {
            inner: MemorySource(bytes),
            reads: std::sync::atomic::AtomicUsize::new(0),
        }
    }

    pub(crate) fn reads(&self) -> usize {
        self.reads.load(std::sync::atomic::Ordering::SeqCst)
    }
}

#[async_trait::async_trait]
impl MediaSource for CountingSource {
    fn len(&self) -> Option<u64> {
        self.inner.len()
    }

    async fn read_at(&self, offset: u64, len: u32) -> Result<Bytes, FetchError> {
        self.reads.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        self.inner.read_at(offset, len).await
    }
}
