//! A session's pipeline in the service (plan section 5, GPU first): chosen once when the session
//! starts ([`ot_engine_playback::pipeline`], tested on its own in `tests/pipeline.rs`), fixed for
//! the life of the session, its lease released with the idle job and taken again before the next
//! one. The GPU argv is checked as text in `ot-engine-audio`'s recipe tests; the card itself runs
//! in the GPU wave (`tests/gpu_invariant.rs` on GPU 1).

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

mod common;

use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use common::FakeLeases;
use ot_engine_audio::ffmpeg::args::{PlaybackPipeline, PlaybackSpec, PlaybackVideo};
use ot_engine_audio::ffmpeg::verify::{HwCaps, NVDEC_DECODERS};
use ot_engine_playback::backend::{
    BackendError, ChildOutput, Gpu, JobLimits, MediaBackend, PixelFormat, Probe, Refusal,
    VideoCodec,
};
use ot_engine_playback::cache::FileKey;
use ot_engine_playback::metrics::{PlaybackMetrics, SessionPath};
use ot_engine_playback::pipeline::Fallback;
use ot_engine_playback::rendition::{EncoderPolicy, Rendition, Route};
use ot_engine_playback::service::{BusyReason, OpenRequest, Playback, PlaybackError, RenderStatus};
use ot_engine_playback::settings::PlaybackSettings;
use tokio::io::AsyncWriteExt as _;

const VIDEO: &[u8] = include_bytes!("fixtures/video_seg2_11s.mp4");
const FILE: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a01";

/// How a job on the card dies.
#[derive(Clone, Copy)]
enum Failure {
    /// The child cannot start.
    Start,
    /// The child writes this many bytes and exits non-zero (an NVDEC refusal mid-stream, an NVENC
    /// session that dies).
    AfterBytes(usize),
}

/// A child's stdout that ends in an error after `limit` bytes of `VIDEO`.
struct DiesAfter {
    pos: usize,
    limit: usize,
}

impl tokio::io::AsyncRead for DiesAfter {
    fn poll_read(
        mut self: std::pin::Pin<&mut Self>,
        _: &mut std::task::Context<'_>,
        buf: &mut tokio::io::ReadBuf<'_>,
    ) -> std::task::Poll<std::io::Result<()>> {
        if self.pos >= self.limit {
            return std::task::Poll::Ready(Err(std::io::Error::other("ffmpeg exited with 1")));
        }
        let n = buf.remaining().min(self.limit - self.pos);
        buf.put_slice(&VIDEO[self.pos..self.pos + n]);
        self.pos += n;
        std::task::Poll::Ready(Ok(()))
    }
}

/// A backend on a fake card whose leases the test refuses at will and whose card jobs it can make
/// fail; it records each job's spec and limits.
struct Fake {
    caps: HwCaps,
    leases: FakeLeases,
    specs: Mutex<Vec<(PlaybackSpec, JobLimits)>>,
    card_failure: Mutex<Option<Failure>>,
}

#[async_trait::async_trait]
impl MediaBackend for Fake {
    async fn fetch(&self, _: &str, dest: &Path, _: u64) -> Result<u64, BackendError> {
        tokio::fs::write(dest, b"source").await.unwrap();
        Ok(6)
    }

    fn free_bytes(&self, _: &Path) -> std::io::Result<u64> {
        Ok(u64::MAX)
    }

    async fn probe(&self, _: &Path) -> Result<Probe, BackendError> {
        Ok(Probe {
            duration_s: 11.0,
            has_video: true,
            video_codec: Some(VideoCodec::H264),
            pix_fmt: Some(PixelFormat::Yuv420p8),
            resolution: Some((1280, 720)),
            audio_streams: 1,
        })
    }

    fn gpu(&self) -> Option<Gpu<'_>> {
        Some(Gpu {
            caps: &self.caps,
            leases: &self.leases,
        })
    }

    async fn start(
        &self,
        _: &Path,
        spec: &PlaybackSpec,
        limits: JobLimits,
    ) -> Result<ChildOutput, BackendError> {
        self.specs.lock().unwrap().push((*spec, limits));
        let on_card =
            matches!(spec.video, PlaybackVideo::Encode { pipeline, .. } if pipeline.uses_gpu());
        let failure = on_card
            .then(|| *self.card_failure.lock().unwrap())
            .flatten();
        match failure {
            Some(Failure::Start) => return Err(BackendError::Start("no NVENC session".into())),
            Some(Failure::AfterBytes(limit)) => {
                return Ok(Box::new(DiesAfter { pos: 0, limit }));
            }
            None => {}
        }
        // A small pipe, so the job is throttled like a real child and later segments stay
        // uncached until they are asked for.
        let (reader, mut writer) = tokio::io::duplex(4096);
        tokio::spawn(async move {
            for chunk in VIDEO.chunks(1024) {
                if writer.write_all(chunk).await.is_err() {
                    return;
                }
            }
        });
        Ok(Box::new(reader))
    }

    async fn scan_keyframes(&self, _: &Path, _: JobLimits) -> Result<ChildOutput, BackendError> {
        Err(BackendError::Start("no scan in this test".into()))
    }
}

fn settings(dir: &Path) -> PlaybackSettings {
    PlaybackSettings {
        cache_dir: dir.to_owned(),
        cache_max_bytes: 1 << 30,
        cache_min_free_bytes: 1 << 30,
        cache_idle_ttl: Duration::from_secs(3600),
        sweep_interval: Duration::from_secs(60),
        source_max_bytes: 1 << 30,
        segment_seconds: 2,
        max_sessions: 4,
        restart_gap_segments: 1,
        ahead_segments: 2,
        session_idle: Duration::from_secs(30),
        session_ttl: Duration::from_secs(300),
        manifest_wait: Duration::from_secs(5),
        segment_wait: Duration::from_secs(5),
        max_box_bytes: 64 << 20,
        max_segment_bytes: 64 << 20,
        copy_max_segment_s: 30,
        threads_per_session: 1,
        cpu_rt_factor: 3.0,
        address_space_mib: 3072,
        gpu_address_space_mib: 16384,
        nice: 10,
    }
}

async fn service(dir: &Path, encode: Option<Refusal>) -> (Arc<Playback>, Arc<Fake>) {
    let fake = Arc::new(Fake {
        caps: HwCaps {
            h264_nvenc: true,
            scale_cuda: true,
            nvdec: NVDEC_DECODERS.to_vec(),
        },
        leases: FakeLeases::default(),
        specs: Mutex::new(Vec::new()),
        card_failure: Mutex::new(None),
    });
    fake.leases.refuse_encode(encode);
    let backend: Arc<dyn MediaBackend> = fake.clone();
    (
        Arc::new(Playback::new(settings(dir), backend).unwrap()),
        fake,
    )
}

fn request(encoder: EncoderPolicy) -> OpenRequest {
    OpenRequest {
        file: FileKey::parse(FILE).unwrap(),
        source_url: "http://src".into(),
        rendition: Rendition {
            route: Route::Video,
            audio_stream: 0,
            max_height: 720,
            pipeline: PlaybackPipeline::Cpu,
        },
        encoder,
        render: false,
    }
}

/// The last job's pipeline and its address-space limit.
fn last_job(fake: &Fake) -> (Option<PlaybackPipeline>, u32) {
    let (spec, limits) = *fake.specs.lock().unwrap().last().unwrap();
    let pipeline = match spec.video {
        PlaybackVideo::Encode { pipeline, .. } => Some(pipeline),
        _ => None,
    };
    (pipeline, limits.address_space_mib)
}

#[tokio::test]
async fn auto_runs_on_the_card_with_the_gpu_address_space_limit() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path(), None).await;
    pb.open("s1", request(EncoderPolicy::Auto)).unwrap();
    pb.segment("s1", 0).await.unwrap();
    assert_eq!(last_job(&fake), (Some(PlaybackPipeline::Gpu), 16384));
    assert_eq!(fake.leases.held(), (1, 0));
}

#[tokio::test]
async fn a_full_house_of_encoders_keeps_nvdec_and_cpu_never_asks() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path(), Some(Refusal::NvencSessions)).await;
    pb.open("s1", request(EncoderPolicy::Auto)).unwrap();
    pb.segment("s1", 0).await.unwrap();
    assert_eq!(last_job(&fake), (Some(PlaybackPipeline::NvdecX264), 16384));
    assert_eq!(fake.leases.held(), (0, 1));

    // No VRAM for decode surfaces either: all on the CPU, nothing more held.
    fake.leases.refuse_decode(Some(Refusal::Vram));
    pb.open("s3", request(EncoderPolicy::Auto)).unwrap();
    pb.segment("s3", 0).await.unwrap();
    assert_eq!(last_job(&fake), (Some(PlaybackPipeline::Cpu), 3072));
    assert_eq!(fake.leases.held(), (0, 1));

    fake.leases.refuse_encode(None);
    pb.open("s2", request(EncoderPolicy::Cpu)).unwrap();
    pb.segment("s2", 0).await.unwrap();
    assert_eq!(last_job(&fake), (Some(PlaybackPipeline::Cpu), 3072));
    assert_eq!(fake.leases.held(), (0, 1), "cpu takes no lease");
}

#[tokio::test]
async fn two_pipelines_never_share_cached_segments() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path(), Some(Refusal::Vram)).await;
    pb.open("cpu", request(EncoderPolicy::Auto)).unwrap();
    let cpu = pb.segment("cpu", 0).await.unwrap();
    assert_eq!(last_job(&fake).0, Some(PlaybackPipeline::Cpu));
    fake.leases.refuse_encode(None);
    pb.open("gpu", request(EncoderPolicy::Auto)).unwrap();
    let gpu = pb.segment("gpu", 0).await.unwrap();
    assert_eq!(last_job(&fake).0, Some(PlaybackPipeline::Gpu));
    assert_ne!(cpu.parent(), gpu.parent());
}

#[tokio::test(start_paused = true)]
async fn the_lease_goes_with_the_idle_job_and_a_session_never_switches_pipeline() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path(), None).await;
    pb.open("s1", request(EncoderPolicy::Auto)).unwrap();
    pb.segment("s1", 0).await.unwrap();
    assert_eq!(fake.leases.held(), (1, 0));

    tokio::time::advance(Duration::from_secs(31)).await;
    pb.sweep().await.unwrap();
    assert_eq!(fake.leases.held(), (0, 0), "released with the idle job");

    // Someone else took the encoder: this session waits (busy) instead of writing x264 segments
    // under an init the player already has.
    fake.leases.refuse_encode(Some(Refusal::NvencSessions));
    assert_eq!(
        pb.segment("s1", 4).await,
        Err(PlaybackError::Busy(BusyReason::Encoder))
    );
    assert_eq!(
        fake.leases.held(),
        (0, 0),
        "nor does it take a decode lease"
    );

    fake.leases.refuse_encode(None);
    pb.segment("s1", 4).await.unwrap();
    assert_eq!(last_job(&fake).0, Some(PlaybackPipeline::Gpu));
    assert_eq!(fake.leases.held(), (1, 0));

    pb.close("s1");
    assert_eq!(fake.leases.held(), (0, 0), "released with the session");
}

/// Records the GPU fallbacks.
#[derive(Debug, Default)]
struct Fallbacks(Mutex<Vec<&'static str>>);

impl PlaybackMetrics for Fallbacks {
    fn session(&self, _: SessionPath) {}
    fn restart(&self) {}
    fn init_mismatch(&self) {}
    fn cache_request(&self, _: bool) {}
    fn evicted(&self, _: u64) {}
    fn refused(&self, _: BusyReason) {}
    fn gpu_fallback(&self, reason: Fallback) {
        self.0.lock().unwrap().push(reason.as_str());
    }
}

async fn service_with_failing_card(
    dir: &Path,
    failure: Failure,
) -> (Arc<Playback>, Arc<Fake>, Arc<Fallbacks>) {
    let (pb, fake) = service(dir, None).await;
    *fake.card_failure.lock().unwrap() = Some(failure);
    let fallbacks = Arc::new(Fallbacks::default());
    let pb = Arc::new(Arc::into_inner(pb).unwrap().with_metrics(fallbacks.clone()));
    (pb, fake, fallbacks)
}

fn pipelines(fake: &Fake) -> Vec<Option<PlaybackPipeline>> {
    fake.specs
        .lock()
        .unwrap()
        .iter()
        .map(|(spec, _)| match spec.video {
            PlaybackVideo::Encode { pipeline, .. } => Some(pipeline),
            _ => None,
        })
        .collect()
}

#[tokio::test]
async fn a_card_job_that_cannot_start_reruns_on_the_cpu_without_failing_the_session() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake, fallbacks) = service_with_failing_card(dir.path(), Failure::Start).await;
    pb.open("s1", request(EncoderPolicy::Auto)).unwrap();

    let segment = pb.segment("s1", 0).await.unwrap();

    assert!(segment.is_file());
    assert_eq!(
        pipelines(&fake),
        vec![Some(PlaybackPipeline::Gpu), Some(PlaybackPipeline::Cpu)]
    );
    assert_eq!(*fallbacks.0.lock().unwrap(), vec!["gpu_job_failed"]);
    assert_eq!(fake.leases.held(), (0, 0), "the card lease went back");
}

#[tokio::test]
async fn a_card_job_that_dies_mid_stream_reruns_on_the_cpu_and_its_partial_output_is_never_served()
{
    let dir = tempfile::tempdir().unwrap();
    // Enough bytes for the init and the first segment, then the child exits non-zero.
    let (pb, fake, fallbacks) =
        service_with_failing_card(dir.path(), Failure::AfterBytes(VIDEO.len() / 3)).await;
    pb.open("s1", request(EncoderPolicy::Auto)).unwrap();
    // The card job writes the first segments, then dies; the last one is not among them.
    pb.segment("s1", 0).await.unwrap();
    let segment = pb.segment("s1", 5).await.unwrap();
    let init = pb.init("s1").await.unwrap();

    assert_eq!(pipelines(&fake).last(), Some(&Some(PlaybackPipeline::Cpu)));
    assert_eq!(*fallbacks.0.lock().unwrap(), vec!["gpu_job_failed"]);
    let cpu_dir = segment.parent().unwrap();
    assert_eq!(
        init.parent().unwrap(),
        cpu_dir,
        "init and segments of one rendition"
    );
    let renditions: Vec<_> = std::fs::read_dir(cpu_dir.parent().unwrap())
        .unwrap()
        .map(|e| e.unwrap().path())
        .filter(|p| p.is_dir())
        .collect();
    assert_eq!(
        renditions,
        vec![cpu_dir.to_owned()],
        "the failed card rendition's files are gone"
    );
}

#[tokio::test]
async fn a_file_whose_card_job_failed_is_not_tried_on_the_card_again() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake, fallbacks) = service_with_failing_card(dir.path(), Failure::Start).await;
    pb.open("s1", request(EncoderPolicy::Auto)).unwrap();
    pb.segment("s1", 0).await.unwrap();
    pb.open("s2", request(EncoderPolicy::Auto)).unwrap();
    let first = pb.segment("s1", 0).await.unwrap();
    let second = pb.segment("s2", 0).await.unwrap();

    assert_eq!(
        pipelines(&fake),
        vec![Some(PlaybackPipeline::Gpu), Some(PlaybackPipeline::Cpu)],
        "the second session never starts a card job"
    );
    assert_eq!(first, second, "it shares the CPU rendition's segments");
    assert_eq!(fake.leases.held(), (0, 0));
    assert_eq!(
        fallbacks.0.lock().unwrap().len(),
        1,
        "one failure, counted once"
    );
}

#[tokio::test]
async fn a_pre_render_whose_card_job_failed_restarts_on_the_cpu() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake, _) = service_with_failing_card(dir.path(), Failure::AfterBytes(1500)).await;
    let mut req = request(EncoderPolicy::Auto);
    req.render = true;
    pb.open("r1", req).unwrap();
    let mut last = None;
    for _ in 0..200 {
        let status = pb.render_status("r1").await.unwrap();
        if matches!(status, RenderStatus::Done { .. }) {
            last = Some(status);
            break;
        }
        assert!(
            !matches!(status, RenderStatus::Failed(_)),
            "a card failure must not fail the render: {status:?}"
        );
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    assert!(matches!(last, Some(RenderStatus::Done { .. })), "{last:?}");
    assert_eq!(pipelines(&fake).last(), Some(&Some(PlaybackPipeline::Cpu)));
}
