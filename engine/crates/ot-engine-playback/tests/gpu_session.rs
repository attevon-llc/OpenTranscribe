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
use ot_engine_playback::rendition::{EncoderPolicy, Rendition, Route};
use ot_engine_playback::service::{BusyReason, OpenRequest, Playback, PlaybackError};
use ot_engine_playback::settings::PlaybackSettings;
use tokio::io::AsyncWriteExt as _;

const VIDEO: &[u8] = include_bytes!("fixtures/video_seg2_11s.mp4");
const FILE: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a01";

/// A backend on a fake card whose leases the test refuses at will; it records each job's spec
/// and limits.
struct Fake {
    caps: HwCaps,
    leases: FakeLeases,
    specs: Mutex<Vec<(PlaybackSpec, JobLimits)>>,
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
