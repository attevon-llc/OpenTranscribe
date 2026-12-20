//! Shared helpers of the media-child tests: the pinned ffmpeg, fixtures it makes, a recording
//! supervisor and an in-memory source.
//!
//! The ffmpeg is the pinned build (`backend/docker/ffmpeg.sh`), never the host's: its path comes
//! from `OT_ENGINE_TEST_FFMPEG`, the build's `test` profile that `scripts/engine/engine-test-ffmpeg.sh`
//! prints (the image's own ffmpeg has no `lavfi`, which the fixtures are made with). A missing
//! binary or another version FAILS the test instead of skipping it (owner rule, 2026-12-06).

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "shared test helpers assert by panicking"
)]
#![expect(
    dead_code,
    reason = "each test binary uses a different subset of the helpers"
)]

use std::os::fd::BorrowedFd;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use bytes::Bytes;
use object_store::ObjectStore;
use ot_engine_audio::child::{OsSupervisor, ReapOutcome, Supervisor};
use ot_engine_audio::decoder::{DecodeLimits, DecodeRequest, DecodeSession, PcmBlock};
use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::decode::FfmpegDecoder;
use ot_engine_audio::ffmpeg::runner::{Limits, Runner, RunnerSettings};
use ot_engine_audio::ffmpeg::verify::PINNED_VERSION;
use ot_engine_audio::ingest::IngestConfig;
use ot_engine_audio::source::{FetchError, HttpTimeouts, MediaSource};
use ot_engine_audio::spool::PcmFormat;
use ot_engine_audio::ssrf::SsrfPolicy;
use ot_engine_core::AudioSeconds;

/// The pinned ffmpeg; panics unless it exists and reports the pinned version.
pub(crate) fn ffmpeg() -> PathBuf {
    let path = PathBuf::from(
        std::env::var("OT_ENGINE_TEST_FFMPEG").unwrap_or_else(|_| "/opt/ffmpeg/bin/ffmpeg".into()),
    );
    let out = std::process::Command::new(&path)
        .arg("-version")
        .env("LD_LIBRARY_PATH", lib_dir(&path))
        .output()
        .unwrap_or_else(|e| {
            panic!(
                "the pinned ffmpeg {PINNED_VERSION} is required at {} (set OT_ENGINE_TEST_FFMPEG to scripts/engine/engine-test-ffmpeg.sh's output): {e}",
                path.display()
            )
        });
    let first = String::from_utf8_lossy(&out.stdout)
        .lines()
        .next()
        .unwrap_or_default()
        .to_owned();
    assert!(
        first.starts_with(&format!("ffmpeg version {PINNED_VERSION} ")),
        "{} is not the pinned ffmpeg {PINNED_VERSION}: {first}",
        path.display()
    );
    path
}

fn lib_dir(ffmpeg: &Path) -> PathBuf {
    ffmpeg.parent().unwrap().parent().unwrap().join("lib")
}

/// Makes a fixture with the pinned ffmpeg (outside the sandbox: test setup only) and returns
/// its bytes. `args` are everything between `ffmpeg -y` and the output path.
pub(crate) fn make(name: &str, args: &[&str]) -> Vec<u8> {
    let ffmpeg = ffmpeg();
    let dir = tempfile::tempdir().unwrap();
    let out = dir.path().join(name);
    let status = std::process::Command::new(&ffmpeg)
        .args(["-hide_banner", "-loglevel", "error", "-y"])
        .args(args)
        .arg(&out)
        .env("LD_LIBRARY_PATH", lib_dir(&ffmpeg))
        .status()
        .unwrap();
    assert!(status.success(), "fixture {name}: {status:?}");
    std::fs::read(out).unwrap()
}

/// `seconds` of a 440 Hz tone at 44.1 kHz, as lavfi input arguments.
pub(crate) fn tone(seconds: u32) -> Vec<String> {
    vec![
        "-f".into(),
        "lavfi".into(),
        "-i".into(),
        format!("sine=f=440:d={seconds}:r=44100"),
    ]
}

/// Records every signal and every reaped child, and signals for real.
#[derive(Default)]
pub(crate) struct Recorder {
    pub terminated: Mutex<Vec<u32>>,
    pub killed: Mutex<usize>,
    pub reaped: Mutex<Vec<ReapOutcome>>,
}

impl Supervisor for Recorder {
    fn terminate(&self, pid: u32) {
        self.terminated.lock().unwrap().push(pid);
        OsSupervisor.terminate(pid);
    }

    fn kill(&self, pidfd: BorrowedFd<'_>) {
        *self.killed.lock().unwrap() += 1;
        OsSupervisor.kill(pidfd);
    }

    fn reaped(&self, outcome: &ReapOutcome) {
        self.reaped.lock().unwrap().push(*outcome);
    }
}

/// Settings over `dir` (input spool and outputs) with the pinned ffmpeg.
pub(crate) fn settings(dir: &Path) -> RunnerSettings {
    RunnerSettings {
        ffmpeg: ffmpeg(),
        input_spool_dir: dir.join("input"),
        input_spool_max_bytes: 1 << 30,
        output_dir: dir.join("output"),
        read_chunk_bytes: 64 * 1024,
        reap_grace: Duration::from_millis(300),
        max_concurrent: 4,
    }
}

pub(crate) fn runner(dir: &Path, recorder: &Arc<Recorder>) -> Arc<Runner> {
    Arc::new(Runner::with(
        settings(dir),
        recorder.clone(),
        Arc::new(ot_engine_audio::metrics::NoMetrics),
    ))
}

pub(crate) fn decoder(dir: &Path, recorder: &Arc<Recorder>) -> FfmpegDecoder {
    FfmpegDecoder::new(
        runner(dir, recorder),
        Duration::from_secs(20),
        Arc::new(ot_engine_audio::metrics::NoMetrics),
    )
}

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

pub(crate) fn request(track: u32) -> DecodeRequest {
    DecodeRequest {
        audio_stream_index: track,
        declared_duration: None,
        limits: DecodeLimits {
            cpu_seconds: 60,
            address_space_mib: 2048,
            wall_clock: Duration::from_secs(120),
            max_samples: u64::MAX,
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

/// The limits of a media child in these tests.
pub(crate) const LIMITS: Limits = Limits {
    cpu_seconds: 120,
    address_space_mib: 2048,
    wall_clock: Duration::from_secs(120),
    nice: 0,
};

/// Runs the pinned ffmpeg or ffprobe from the same prefix (test setup, outside the sandbox).
pub(crate) fn pinned(tool: &str, args: &[&str]) -> Vec<u8> {
    let ffmpeg = ffmpeg();
    let prefix = ffmpeg.parent().unwrap().parent().unwrap();
    let out = std::process::Command::new(prefix.join("bin").join(tool))
        .args(args)
        .env("LD_LIBRARY_PATH", prefix.join("lib"))
        .output()
        .unwrap();
    assert!(out.status.success(), "{tool} {args:?}: {out:?}");
    out.stdout
}

/// What the probe reports of `bytes`.
pub(crate) async fn info_of(
    runner: &Runner,
    bytes: Vec<u8>,
) -> ot_engine_audio::ffmpeg::media::MediaInfo {
    ot_engine_audio::ffmpeg::media::probe(runner, Arc::new(MemorySource(bytes)), LIMITS)
        .await
        .unwrap()
}

/// An ingest configuration for the tests: scratch under `scratch`, a short HTTP timeout, the
/// default SSRF policy and a real-time floor of 20x.
pub(crate) fn ingest_config(
    scratch: &Path,
    upload_root: Option<PathBuf>,
    object_store: Option<Arc<dyn ObjectStore>>,
    wall_clock: Duration,
) -> IngestConfig {
    IngestConfig {
        scratch_root: scratch.to_path_buf(),
        upload_root,
        ssrf: Arc::new(SsrfPolicy::default()),
        http: HttpTimeouts {
            connect: Duration::from_secs(1),
            read: Duration::from_secs(1),
            total: Duration::from_secs(2),
            max_retries: 0,
        },
        object_store,
        min_rt_factor: 20.0,
        unknown_duration: AudioSeconds(3600.0),
        address_space_mib: 1024,
        wall_clock,
        max_samples: u64::MAX,
    }
}
