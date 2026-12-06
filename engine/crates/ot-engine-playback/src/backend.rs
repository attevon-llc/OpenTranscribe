//! What the playback service needs from the media child, as a trait the server implements over
//! `ot-engine-audio`'s sandboxed ffmpeg runner (DR-4 design (b)). The crate never starts a
//! process: a second child runner is exactly what the plan forbids.

use std::path::Path;

use tokio::io::AsyncRead;

use crate::argv::JobArgs;

/// What a probe of the spooled source found.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Probe {
    /// Duration, seconds.
    pub duration_s: f64,
    /// Whether the source has a video stream.
    pub has_video: bool,
    /// Number of audio streams.
    pub audio_streams: u32,
}

/// Bounds of one job's child.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct JobLimits {
    /// `RLIMIT_CPU`, seconds.
    pub cpu_seconds: u32,
    /// `RLIMIT_AS`, MiB.
    pub address_space_mib: u32,
}

/// The stdout of a running child. Dropping it ends the child (the runner closes its pipes,
/// sends SIGTERM and reaps it).
pub type ChildOutput = Box<dyn AsyncRead + Send + Unpin>;

/// A backend call that failed.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum BackendError {
    /// The source is larger than `source_max_bytes`.
    #[error("the source is larger than the playback cache accepts")]
    TooLarge,
    /// The source could not be read (presign expired, host refused, I/O).
    #[error("source: {0}")]
    Source(String),
    /// The source is not media the child can open.
    #[error("probe: {0}")]
    Probe(String),
    /// The child could not be started.
    #[error("start: {0}")]
    Start(String),
}

/// The media child, as the playback service uses it.
#[async_trait::async_trait]
pub trait MediaBackend: Send + Sync + 'static {
    /// Copies the source at `url` to `dest` (a new file, mode 0600), at most `max_bytes`.
    /// Returns the bytes written.
    ///
    /// # Errors
    /// [`BackendError::TooLarge`] or [`BackendError::Source`]; `dest` may be left partial (the
    /// caller removes it).
    async fn fetch(&self, url: &str, dest: &Path, max_bytes: u64) -> Result<u64, BackendError>;

    /// Probes a spooled source.
    ///
    /// # Errors
    /// [`BackendError::Probe`].
    async fn probe(&self, source: &Path) -> Result<Probe, BackendError>;

    /// Starts a job's child over `source` with `args`, writing fragmented MP4 to its stdout.
    ///
    /// # Errors
    /// [`BackendError::Start`].
    async fn start(
        &self,
        source: &Path,
        args: &JobArgs,
        limits: JobLimits,
    ) -> Result<ChildOutput, BackendError>;
}
