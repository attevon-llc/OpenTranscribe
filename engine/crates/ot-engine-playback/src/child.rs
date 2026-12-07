//! [`MediaBackend`] over `ot-engine-audio`'s sandboxed ffmpeg runner (DR-4 design (b)): the
//! source comes in through the presigned-URL source (SSRF policy, bounded retries) into the
//! playback cache, and every probe and job runs the pinned ffmpeg in the sandbox, reading that
//! copy in place ([`Runner::start_file`]) so a seek restart never copies the source again.

use std::path::Path;
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::Duration;

use ot_engine_audio::ffmpeg::args::{PlaybackSpec, Recipe};
use ot_engine_audio::ffmpeg::input::{InputError, spool};
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media::probe_file;
use ot_engine_audio::ffmpeg::runner::{Exit, Finished, Limits, Runner};
use ot_engine_audio::ffmpeg::verify::{HwCaps, hardware};
use ot_engine_audio::source::{ByteCounter, HttpTimeouts, MediaSource as _, PresignedUrlSource};
use ot_engine_audio::ssrf::SsrfPolicy;
use tokio::io::{AsyncRead, ReadBuf};
use tokio::sync::OnceCell;

use crate::backend::{
    BackendError, ChildOutput, Gpu, GpuLeases, JobLimits, MediaBackend, PixelFormat, Probe,
    VideoCodec,
};

/// Bounds of a probe child.
const PROBE_LIMITS: Limits = Limits {
    cpu_seconds: 30,
    address_space_mib: 1024,
    wall_clock: Duration::from_secs(60),
    nice: 0,
};

/// Slack on a job's wall clock beyond its CPU limit: a throttled job sits blocked on its pipe
/// while the viewer watches, and the session's idle timer ends it long before this.
const JOB_WALL_FACTOR: u64 = 4;

/// The media child as the playback service uses it.
pub struct ChildBackend {
    runner: Arc<Runner>,
    ssrf: Arc<SsrfPolicy>,
    http: HttpTimeouts,
    gpu: Option<GpuParts>,
}

impl std::fmt::Debug for ChildBackend {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ChildBackend")
            .field("http", &self.http)
            .field("gpu", &self.gpu.is_some())
            .finish_non_exhaustive()
    }
}

/// The card's leases and what the ffmpeg can do there, asked once, on the first probe.
struct GpuParts {
    leases: Arc<dyn GpuLeases>,
    caps: OnceCell<HwCaps>,
}

impl ChildBackend {
    /// A backend on `runner` (a playback-only instance, so jobs never take decode slots),
    /// fetching presigned URLs under `ssrf` with `http` bounds.
    #[must_use]
    pub fn new(runner: Arc<Runner>, ssrf: Arc<SsrfPolicy>, http: HttpTimeouts) -> Self {
        Self {
            runner,
            ssrf,
            http,
            gpu: None,
        }
    }

    /// A backend on a host with a card, whose sessions lease from `leases` (none: everything
    /// runs on the CPU).
    #[must_use]
    pub fn with_gpu(mut self, leases: Arc<dyn GpuLeases>) -> Self {
        self.gpu = Some(GpuParts {
            leases,
            caps: OnceCell::new(),
        });
        self
    }

    /// Asks the ffmpeg what it can do on the card, once; a binary that cannot answer can do
    /// nothing there.
    async fn learn_caps(&self) {
        let Some(gpu) = &self.gpu else {
            return;
        };
        gpu.caps
            .get_or_init(|| async {
                match hardware(&self.runner).await {
                    Ok(caps) => {
                        tracing::info!(?caps, "playback: the ffmpeg's GPU capabilities");
                        caps
                    }
                    Err(e) => {
                        tracing::warn!(error = %e, "playback: the ffmpeg's GPU capabilities are unknown; encoding on the CPU");
                        HwCaps::default()
                    }
                }
            })
            .await;
    }

    async fn run(
        &self,
        recipe: &Recipe,
        source: &Path,
        limits: JobLimits,
    ) -> Result<ChildOutput, BackendError> {
        let limits = Limits {
            cpu_seconds: limits.cpu_seconds,
            address_space_mib: limits.address_space_mib,
            wall_clock: Duration::from_secs(u64::from(limits.cpu_seconds) * JOB_WALL_FACTOR),
            nice: limits.nice,
        };
        let running = self
            .runner
            .start_file(recipe, source, limits)
            .await
            .map_err(|e| BackendError::Start(e.to_string()))?;
        let (stdout, exit) = running.split_stdout();
        Ok(Box::new(Output {
            stdout,
            exit: Box::pin(exit),
            ended: None,
        }))
    }
}

#[async_trait::async_trait]
impl MediaBackend for ChildBackend {
    async fn fetch(&self, url: &str, dest: &Path, max_bytes: u64) -> Result<u64, BackendError> {
        let source = PresignedUrlSource::open(
            url,
            Arc::clone(&self.ssrf),
            self.http,
            Arc::new(ByteCounter::default()),
        )
        .await
        .map_err(|e| BackendError::Source(e.to_string()))?;
        let size = source.len().unwrap_or_default();
        let dir = dest
            .parent()
            .ok_or_else(|| BackendError::Source("the cache path has no directory".into()))?;
        let chunk = self.runner.settings().read_chunk_bytes;
        let copy = spool(&source, dir, max_bytes, chunk)
            .await
            .map_err(|e| match e {
                InputError::TooLarge => BackendError::TooLarge,
                other => BackendError::Source(other.to_string()),
            })?;
        copy.persist(dest)
            .map_err(|e| BackendError::Source(e.to_string()))?;
        Ok(size)
    }

    fn free_bytes(&self, dir: &Path) -> std::io::Result<u64> {
        let st = rustix::fs::statvfs(dir)?;
        Ok(st.f_bavail.saturating_mul(st.f_frsize))
    }

    async fn probe(&self, source: &Path) -> Result<Probe, BackendError> {
        self.learn_caps().await;
        let info = probe_file(&self.runner, source, PROBE_LIMITS)
            .await
            .map_err(|e| BackendError::Probe(e.to_string()))?;
        let duration_s = info
            .duration_s
            .ok_or_else(|| BackendError::Probe("the container declares no duration".into()))?;
        let count = |kind| info.streams.iter().filter(|s| s.kind == kind).count();
        let video = info.streams.iter().find(|s| s.kind == StreamKind::Video);
        let video_codec = video.map(|s| VideoCodec::from_name(&s.codec));
        let pix_fmt = video
            .and_then(|s| s.pix_fmt.as_deref())
            .map(PixelFormat::from_name);
        let resolution = video.and_then(|s| s.width.zip(s.height));
        Ok(Probe {
            duration_s,
            has_video: count(StreamKind::Video) > 0,
            video_codec,
            pix_fmt,
            resolution,
            audio_streams: u32::try_from(count(StreamKind::Audio)).unwrap_or(u32::MAX),
        })
    }

    fn gpu(&self) -> Option<Gpu<'_>> {
        let gpu = self.gpu.as_ref()?;
        Some(Gpu {
            caps: gpu.caps.get()?,
            leases: &*gpu.leases,
        })
    }

    async fn start(
        &self,
        source: &Path,
        spec: &PlaybackSpec,
        limits: JobLimits,
    ) -> Result<ChildOutput, BackendError> {
        self.run(&Recipe::playback(spec), source, limits).await
    }

    async fn scan_keyframes(
        &self,
        source: &Path,
        limits: JobLimits,
    ) -> Result<ChildOutput, BackendError> {
        self.run(&Recipe::keyframe_scan(), source, limits).await
    }
}

/// The child's stdout, which fails at its end when the child did not exit with status 0: a
/// child that dies at start (an NVENC session that cannot open, an NVDEC refusal) writes nothing,
/// and a clean end of stream would read as a finished job with no segments. Dropping it drops
/// the [`Exit`], which ends and reaps the child.
struct Output {
    stdout: tokio::process::ChildStdout,
    exit: Pin<Box<Exit>>,
    /// The child's end, once known: `Ok` when it succeeded; kept so a read after the end of the
    /// stream answers again instead of polling a finished future.
    ended: Option<Result<(), String>>,
}

impl AsyncRead for Output {
    fn poll_read(
        self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<std::io::Result<()>> {
        let this = self.get_mut();
        if buf.remaining() == 0 {
            return Poll::Ready(Ok(()));
        }
        let before = buf.filled().len();
        std::task::ready!(Pin::new(&mut this.stdout).poll_read(cx, buf))?;
        if buf.filled().len() > before {
            return Poll::Ready(Ok(()));
        }
        // End of stream: the child is exiting; its status decides whether that was a success.
        if this.ended.is_none() {
            let finished = std::task::ready!(this.exit.as_mut().poll(cx));
            this.ended = Some(if finished.succeeded() {
                Ok(())
            } else {
                Err(failure(&finished))
            });
        }
        Poll::Ready(match &this.ended {
            Some(Err(why)) => Err(std::io::Error::other(why.clone())),
            _ => Ok(()),
        })
    }
}

fn failure(finished: &Finished) -> String {
    format!(
        "ffmpeg did not finish: {:?}, exit {:?}",
        finished.ended, finished.exit
    )
}
