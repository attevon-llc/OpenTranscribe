//! What the playback service needs from the media child, as a trait: [`crate::child`]
//! implements it over `ot-engine-audio`'s sandboxed ffmpeg runner (DR-4 design (b)), and the
//! tests replay recorded streams through it.

use std::path::Path;

use tokio::io::AsyncRead;

use ot_engine_audio::ffmpeg::args::PlaybackSpec;

/// The video codecs of the source that matter to a copy rendition.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum VideoCodec {
    /// H.264 / AVC.
    H264,
    /// H.265 / HEVC (MP4 needs the `hvc1` sample entry for Safari).
    Hevc,
    /// VP9.
    Vp9,
    /// AV1.
    Av1,
    /// Anything else: only an encoded rendition can play it.
    Other,
}

impl VideoCodec {
    /// The codec of an ffmpeg codec name (`h264`, `hevc`, ...).
    #[must_use]
    pub fn from_name(name: &str) -> Self {
        match name {
            "h264" => Self::H264,
            "hevc" => Self::Hevc,
            "vp9" => Self::Vp9,
            "av1" => Self::Av1,
            _ => Self::Other,
        }
    }

    /// Whether browsers play this codec from fragmented MP4, so its packets can be copied.
    #[must_use]
    pub fn copyable(self) -> bool {
        self != Self::Other
    }

    /// The `-tag:v` the MP4 muxer needs, when the default sample entry does not play everywhere.
    #[must_use]
    pub fn mp4_tag(self) -> Option<&'static str> {
        (self == Self::Hevc).then_some("hvc1")
    }
}

/// What a probe of the spooled source found.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Probe {
    /// Duration, seconds.
    pub duration_s: f64,
    /// Whether the source has a video stream.
    pub has_video: bool,
    /// The first video stream's codec; `None` without video.
    pub video_codec: Option<VideoCodec>,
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
    /// Niceness of the child at least: playback is background work next to live transcription.
    pub nice: i32,
}

/// The stdout of a running child. Dropping it ends the child (the runner closes its pipes,
/// sends SIGTERM and reaps it).
pub type ChildOutput = Box<dyn AsyncRead + Send + Unpin>;

/// What an NVENC session holds on the card while a job may use it (an open-session slot and a
/// VRAM lease); dropping it gives both back.
pub type EncoderLease = Box<dyn Send + Sync>;

/// Where hardware encoder sessions come from; the server implements it over the VRAM governor.
pub trait EncoderLeases: Send + Sync + 'static {
    /// A lease on one hardware encoder session, or `None` when there is no free one.
    fn acquire(&self) -> Option<EncoderLease>;
}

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

    /// A lease on the card's hardware encoder, when this host has one free: fewer open NVENC
    /// sessions than the driver and `nvenc_max_sessions` allow, and VRAM for another. `None`:
    /// encode on the CPU. A host without a GPU never has one, which is the default.
    fn acquire_nvenc(&self) -> Option<EncoderLease> {
        None
    }

    /// Starts a job's child over `source`, writing `spec`'s fragmented MP4 to its stdout.
    ///
    /// # Errors
    /// [`BackendError::Start`].
    async fn start(
        &self,
        source: &Path,
        spec: &PlaybackSpec,
        limits: JobLimits,
    ) -> Result<ChildOutput, BackendError>;

    /// Starts the keyframe scan of a copy rendition over `source` (`Recipe::keyframe_scan`): the
    /// video packets as fragmented MP4 on the child's stdout, read by [`crate::keyframes`].
    ///
    /// # Errors
    /// [`BackendError::Start`].
    async fn scan_keyframes(
        &self,
        source: &Path,
        limits: JobLimits,
    ) -> Result<ChildOutput, BackendError>;
}
