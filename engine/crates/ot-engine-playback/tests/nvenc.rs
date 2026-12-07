//! The hardware encoder choice (plan section 5): NVENC when the host has a free encoder session,
//! libx264 otherwise, fixed for the life of a session, released with its job. The NVENC argv is
//! checked as text in `ot-engine-audio`'s recipe tests; the encoder itself runs in the GPU wave (a pinned FFmpeg 9.1 with
//! `h264_nvenc` on GPU 1).

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use ot_engine_audio::ffmpeg::args::{PlaybackEncoder, PlaybackSpec, PlaybackVideo};
use ot_engine_playback::backend::{
    BackendError, ChildOutput, EncoderLease, JobLimits, MediaBackend, Probe, VideoCodec,
};
use ot_engine_playback::cache::FileKey;
use ot_engine_playback::rendition::{Encoder, EncoderPolicy, Rendition, Route};
use ot_engine_playback::service::{OpenRequest, Playback, PlaybackError};
use ot_engine_playback::settings::PlaybackSettings;
use tokio::io::AsyncWriteExt as _;

const VIDEO: &[u8] = include_bytes!("fixtures/video_seg2_11s.mp4");
const FILE: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a01";

/// A backend whose hardware encoder the test switches, counting the leases it hands out.
struct Fake {
    free: AtomicBool,
    live: Arc<AtomicUsize>,
    specs: Mutex<Vec<PlaybackSpec>>,
}

struct Slot(Arc<AtomicUsize>);
impl Drop for Slot {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

#[async_trait::async_trait]
impl MediaBackend for Fake {
    async fn fetch(&self, _: &str, dest: &Path, _: u64) -> Result<u64, BackendError> {
        tokio::fs::write(dest, b"source").await.unwrap();
        Ok(6)
    }

    async fn probe(&self, _: &Path) -> Result<Probe, BackendError> {
        Ok(Probe {
            duration_s: 11.0,
            has_video: true,
            video_codec: Some(VideoCodec::Other),
            audio_streams: 1,
        })
    }

    fn acquire_nvenc(&self) -> Option<EncoderLease> {
        if !self.free.load(Ordering::SeqCst) {
            return None;
        }
        self.live.fetch_add(1, Ordering::SeqCst);
        Some(Box::new(Slot(Arc::clone(&self.live))))
    }

    async fn start(
        &self,
        _: &Path,
        spec: &PlaybackSpec,
        _: JobLimits,
    ) -> Result<ChildOutput, BackendError> {
        self.specs.lock().unwrap().push(*spec);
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
        cache_idle_ttl: Duration::from_secs(3600),
        sweep_interval: Duration::from_secs(60),
        source_max_bytes: 1 << 30,
        segment_seconds: 2,
        max_sessions: 2,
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
        nice: 10,
    }
}

async fn service(dir: &Path, free: bool) -> (Arc<Playback>, Arc<Fake>) {
    let fake = Arc::new(Fake {
        free: AtomicBool::new(free),
        live: Arc::default(),
        specs: Mutex::new(Vec::new()),
    });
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
            encoder: Encoder::Cpu,
        },
        encoder,
        render: false,
    }
}

fn last_encoder(fake: &Fake) -> Option<PlaybackEncoder> {
    match fake.specs.lock().unwrap().last().unwrap().video {
        PlaybackVideo::Encode { encoder, .. } => Some(encoder),
        _ => None,
    }
}

#[tokio::test]
async fn auto_uses_the_hardware_encoder_when_one_is_free() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path(), true).await;
    pb.open("s1", request(EncoderPolicy::Auto)).unwrap();
    pb.segment("s1", 0).await.unwrap();
    assert_eq!(last_encoder(&fake), Some(PlaybackEncoder::Nvenc));
    assert_eq!(fake.live.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn auto_falls_back_to_x264_when_none_is_free_and_cpu_never_asks() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path(), false).await;
    pb.open("s1", request(EncoderPolicy::Auto)).unwrap();
    pb.segment("s1", 0).await.unwrap();
    assert_eq!(last_encoder(&fake), Some(PlaybackEncoder::X264));

    fake.free.store(true, Ordering::SeqCst);
    pb.open("s2", request(EncoderPolicy::Cpu)).unwrap();
    pb.segment("s2", 0).await.unwrap();
    assert_eq!(last_encoder(&fake), Some(PlaybackEncoder::X264));
    assert_eq!(
        fake.live.load(Ordering::SeqCst),
        0,
        "cpu does not take a lease"
    );
}

#[tokio::test]
async fn the_two_encoders_never_share_cached_segments() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path(), false).await;
    pb.open("cpu", request(EncoderPolicy::Auto)).unwrap();
    let cpu = pb.segment("cpu", 0).await.unwrap();
    fake.free.store(true, Ordering::SeqCst);
    pb.open("gpu", request(EncoderPolicy::Auto)).unwrap();
    let gpu = pb.segment("gpu", 0).await.unwrap();
    assert_ne!(cpu.parent(), gpu.parent());
}

#[tokio::test(start_paused = true)]
async fn the_lease_goes_with_the_idle_job_and_a_session_never_switches_encoder() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path(), true).await;
    pb.open("s1", request(EncoderPolicy::Auto)).unwrap();
    pb.segment("s1", 0).await.unwrap();
    assert_eq!(fake.live.load(Ordering::SeqCst), 1);

    tokio::time::advance(Duration::from_secs(31)).await;
    pb.sweep().await.unwrap();
    assert_eq!(
        fake.live.load(Ordering::SeqCst),
        0,
        "released with the idle job"
    );

    // Someone else took the encoder: this session waits (busy) instead of writing x264 segments
    // under an init the player already has.
    fake.free.store(false, Ordering::SeqCst);
    assert_eq!(pb.segment("s1", 4).await, Err(PlaybackError::Busy));

    fake.free.store(true, Ordering::SeqCst);
    pb.segment("s1", 4).await.unwrap();
    assert_eq!(last_encoder(&fake), Some(PlaybackEncoder::Nvenc));
    assert_eq!(fake.live.load(Ordering::SeqCst), 1);

    pb.close("s1");
    assert_eq!(
        fake.live.load(Ordering::SeqCst),
        0,
        "released with the session"
    );
}
