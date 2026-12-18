//! What the playback service needs from the media child, as a trait: [`crate::child`]
//! implements it over `ot-engine-audio`'s sandboxed ffmpeg runner (DR-4 design (b)), and the
//! tests replay recorded streams through it.

use std::path::Path;

use tokio::io::AsyncRead;

use ot_engine_audio::ffmpeg::args::PlaybackSpec;
use ot_engine_audio::ffmpeg::verify::HwCaps;

/// The video codecs of the source that matter to a copy rendition or to NVDEC.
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
    /// VP8 (no browser plays it from MP4).
    Vp8,
    /// MPEG-2 video.
    Mpeg2,
    /// MPEG-4 Part 2.
    Mpeg4,
    /// VC-1.
    Vc1,
    /// Anything else: only an encoded rendition on the CPU can play it.
    Other,
}

impl VideoCodec {
    /// The codec of an ffmpeg codec name (`h264`, `hevc`, ...).
    #[must_use]
    pub(crate) fn from_name(name: &str) -> Self {
        match name {
            "h264" => Self::H264,
            "hevc" => Self::Hevc,
            "vp9" => Self::Vp9,
            "av1" => Self::Av1,
            "vp8" => Self::Vp8,
            "mpeg2video" => Self::Mpeg2,
            "mpeg4" => Self::Mpeg4,
            "vc1" => Self::Vc1,
            _ => Self::Other,
        }
    }

    /// The ffmpeg decoder name, `None` for [`VideoCodec::Other`].
    #[must_use]
    pub(crate) fn ffmpeg_name(self) -> Option<&'static str> {
        Some(match self {
            Self::H264 => "h264",
            Self::Hevc => "hevc",
            Self::Vp9 => "vp9",
            Self::Av1 => "av1",
            Self::Vp8 => "vp8",
            Self::Mpeg2 => "mpeg2video",
            Self::Mpeg4 => "mpeg4",
            Self::Vc1 => "vc1",
            Self::Other => return None,
        })
    }

    /// Whether browsers play this codec from fragmented MP4, so its packets can be copied.
    #[must_use]
    pub(crate) fn copyable(self) -> bool {
        matches!(self, Self::H264 | Self::Hevc | Self::Vp9 | Self::Av1)
    }

    /// The `-tag:v` the MP4 muxer needs, when the default sample entry does not play everywhere.
    #[must_use]
    pub(crate) fn mp4_tag(self) -> Option<&'static str> {
        (self == Self::Hevc).then_some("hvc1")
    }
}

/// The layout of the source's decoded pictures, as far as NVDEC cares.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PixelFormat {
    /// 8-bit 4:2:0 (`yuv420p`, `yuvj420p`, `nv12`).
    Yuv420p8,
    /// 10-bit 4:2:0 (`yuv420p10le`, `p010le`).
    Yuv420p10,
    /// Anything else (4:2:2, 4:4:4, RGB, 12-bit, ...).
    Other,
}

impl PixelFormat {
    /// The layout of an ffmpeg pixel-format name.
    #[must_use]
    pub(crate) fn from_name(name: &str) -> Self {
        match name {
            "yuv420p" | "yuvj420p" | "nv12" => Self::Yuv420p8,
            "yuv420p10le" | "p010le" => Self::Yuv420p10,
            _ => Self::Other,
        }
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
    /// The first video stream's pixel format; `None` without video or when the log names none.
    pub pix_fmt: Option<PixelFormat>,
    /// The first video stream's width and height, pixels; `None` without video or when the log
    /// names none.
    pub resolution: Option<(u32, u32)>,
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

/// What a GPU session holds on the card while a job may use it (VRAM and, for an encoding
/// session, an NVENC session slot); dropping it gives them back.
pub type GpuLease = Box<dyn Send + Sync>;

/// What a session uses the card for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GpuUse {
    /// NVDEC only: its VRAM.
    Decode,
    /// NVENC (with or without NVDEC): an NVENC session slot and its VRAM.
    Encode,
}

/// Why the card refused a lease.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refusal {
    /// The VRAM governor has no room without evicting (live transcription comes first).
    Vram,
    /// `nvenc_max_sessions` NVENC sessions are open.
    NvencSessions,
}

/// Where GPU sessions come from; the server implements it over the VRAM governor.
pub trait GpuLeases: Send + Sync + 'static {
    /// A lease for `use_`.
    ///
    /// # Errors
    /// [`Refusal`] naming what is full.
    fn acquire(&self, use_: GpuUse) -> Result<GpuLease, Refusal>;
}

/// The card as playback sees it: what the ffmpeg can do there, and its leases.
#[derive(Clone, Copy)]
pub struct Gpu<'a> {
    /// The binary's NVENC, NVDEC and `scale_cuda` build options.
    pub caps: &'a HwCaps,
    /// The lease source.
    pub leases: &'a dyn GpuLeases,
}

impl std::fmt::Debug for Gpu<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Gpu")
            .field("caps", self.caps)
            .finish_non_exhaustive()
    }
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

    /// Free space of the file system holding `dir`, bytes (what an unprivileged writer may
    /// still use). A single `statvfs` call, cheap enough for the request path.
    ///
    /// # Errors
    /// The I/O error of the call.
    fn free_bytes(&self, dir: &Path) -> std::io::Result<u64>;

    /// Probes a spooled source.
    ///
    /// # Errors
    /// [`BackendError::Probe`].
    async fn probe(&self, source: &Path) -> Result<Probe, BackendError>;

    /// The card, once this host has one and its ffmpeg's capabilities are known (after the
    /// first [`MediaBackend::probe`]). `None`: everything runs on the CPU, which is the default.
    fn gpu(&self) -> Option<Gpu<'_>> {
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
