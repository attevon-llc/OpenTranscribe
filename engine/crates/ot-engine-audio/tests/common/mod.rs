//! Shared helpers of the child-supervision tests.

#![expect(
    clippy::unwrap_used,
    reason = "shared test helpers assert by panicking"
)]

use std::sync::{Arc, Mutex};
use std::time::Duration;

use bytes::Bytes;
use ot_engine_audio::child::{ChildCommand, ReapOutcome, Supervisor};
use ot_engine_audio::decoder::{DecodeLimits, DecodeRequest, DecodeSession, PcmBlock};
use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::session::{ChildDecoder, ChildSettings};
use ot_engine_audio::source::{FetchError, MediaSource};
use ot_engine_audio::spool::PcmFormat;

pub const FAKE_CHILD: &str = env!("CARGO_BIN_EXE_fake-child");

/// An object held in memory.
pub struct MemorySource(pub Vec<u8>);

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
pub struct BrokenSource(pub u64);

#[async_trait::async_trait]
impl MediaSource for BrokenSource {
    fn len(&self) -> Option<u64> {
        Some(self.0)
    }

    async fn read_at(&self, _: u64, _: u32) -> Result<Bytes, FetchError> {
        Err(FetchError::Timeout)
    }
}

/// Records every signal and every reaped child.
#[derive(Default)]
pub struct Recorder {
    pub terminated: Mutex<Vec<u32>>,
    pub reaped: Mutex<Vec<ReapOutcome>>,
}

impl Supervisor for Recorder {
    fn terminate(&self, pid: u32) {
        self.terminated.lock().unwrap().push(pid);
        // Real termination, so a test that sends it leaves no child behind.
        ot_engine_audio::child::OsSupervisor.terminate(pid);
    }

    fn reaped(&self, outcome: &ReapOutcome) {
        self.reaped.lock().unwrap().push(*outcome);
    }
}

pub fn settings() -> ChildSettings {
    ChildSettings {
        read_ahead_bytes: 1 << 20,
        read_chunk_bytes: 64 * 1024,
        reap_grace: Duration::from_millis(300),
        first_audio_timeout: Duration::from_secs(10),
    }
}

pub fn command(args: &[&str]) -> ChildCommand {
    ChildCommand {
        program: FAKE_CHILD.into(),
        args: args.iter().map(Into::into).collect(),
    }
}

pub fn decoder(args: &[&str], recorder: &Arc<Recorder>) -> ChildDecoder {
    ChildDecoder::with(
        command(args),
        settings(),
        recorder.clone(),
        Arc::new(ot_engine_audio::metrics::NoMetrics),
    )
}

pub fn request(track: u32, max_samples: u64) -> DecodeRequest {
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
pub async fn drain(session: &mut DecodeSession) -> (Vec<PcmBlock>, Option<DecodeError>) {
    let mut blocks = Vec::new();
    while let Some(item) = session.blocks.recv().await {
        match item {
            Ok(block) => blocks.push(block),
            Err(error) => return (blocks, Some(error)),
        }
    }
    (blocks, None)
}
