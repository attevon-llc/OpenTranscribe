//! Pre-renders (plan section 6, `pre_render`): the whole rendition is written from segment 0,
//! unthrottled, driven by the caller's polling, and not ended by idleness.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_audio::ffmpeg::args::{PlaybackPipeline, PlaybackSpec};
use ot_engine_playback::backend::{
    BackendError, ChildOutput, JobLimits, MediaBackend, Probe, VideoCodec,
};
use ot_engine_playback::cache::FileKey;
use ot_engine_playback::rendition::{EncoderPolicy, Rendition, Route};
use ot_engine_playback::service::{OpenRequest, Playback, RenderStatus};
use ot_engine_playback::settings::PlaybackSettings;
use tokio::io::AsyncWriteExt as _;

const VIDEO: &[u8] = include_bytes!("fixtures/video_seg2_11s.mp4");
const FILE: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a01";
const OTHER: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a02";

/// A child that replays the fixture at once, or, when `stall`, writes the first kilobyte and then
/// hangs (a long render).
struct Fake {
    stall: bool,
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
            video_codec: Some(VideoCodec::Other),
            pix_fmt: None,
            resolution: Some((1280, 720)),
            audio_streams: 1,
        })
    }

    async fn start(
        &self,
        _: &Path,
        _: &PlaybackSpec,
        _: JobLimits,
    ) -> Result<ChildOutput, BackendError> {
        let (reader, mut writer) = tokio::io::duplex(VIDEO.len() + 1);
        if self.stall {
            writer.write_all(&VIDEO[..1024]).await.unwrap();
            tokio::spawn(async move {
                let _held = writer;
                std::future::pending::<()>().await;
            });
        } else {
            writer.write_all(VIDEO).await.unwrap();
        }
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
        max_sessions: 1,
        restart_gap_segments: 1,
        // A viewer's job would stop two segments ahead; a render must not.
        ahead_segments: 1,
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

async fn service(dir: &Path, stall: bool) -> Arc<Playback> {
    let backend: Arc<dyn MediaBackend> = Arc::new(Fake { stall });
    Arc::new(Playback::new(settings(dir), backend).unwrap())
}

fn request(file: &str, render: bool) -> OpenRequest {
    OpenRequest {
        file: FileKey::parse(file).unwrap(),
        source_url: "http://src".into(),
        rendition: Rendition {
            route: Route::Video,
            audio_stream: 0,
            max_height: 720,
            pipeline: PlaybackPipeline::Cpu,
        },
        encoder: EncoderPolicy::Cpu,
        render,
    }
}

/// Polls until the render is no longer preparing or rendering.
async fn finish(pb: &Playback, sid: &str) -> RenderStatus {
    for _ in 0..500 {
        match pb.render_status(sid).await.unwrap() {
            RenderStatus::Preparing | RenderStatus::Rendering { .. } => {
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
            settled => return settled,
        }
    }
    panic!("the render did not settle");
}

#[tokio::test]
async fn a_render_writes_every_segment_whatever_the_viewer_throttle() {
    let dir = tempfile::tempdir().unwrap();
    let pb = service(dir.path(), false).await;
    pb.open("r1", request(FILE, true)).unwrap();
    assert_eq!(finish(&pb, "r1").await, RenderStatus::Done { total: 6 });
    for n in 0..6 {
        assert!(pb.segment("r1", n).await.unwrap().exists(), "segment {n}");
    }
    assert!(pb.init("r1").await.unwrap().exists());
}

#[tokio::test]
async fn a_viewer_session_is_not_a_render() {
    let dir = tempfile::tempdir().unwrap();
    let pb = service(dir.path(), false).await;
    pb.open("v1", request(FILE, false)).unwrap();
    assert!(pb.render_status("v1").await.is_err());
    assert!(pb.render_status("nope").await.is_err());
}

#[tokio::test(start_paused = true)]
async fn an_idle_render_keeps_its_job_while_a_viewer_s_does_not() {
    let dir = tempfile::tempdir().unwrap();
    let pb = service(dir.path(), true).await;
    pb.open("r1", request(FILE, true)).unwrap();
    loop {
        if matches!(
            pb.render_status("r1").await.unwrap(),
            RenderStatus::Rendering { .. }
        ) {
            break;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    tokio::time::advance(Duration::from_secs(31)).await;
    pb.sweep().await.unwrap();
    assert_eq!(pb.status().jobs, 1, "the render's job survives idleness");
}

#[tokio::test]
async fn a_render_waits_for_a_free_job_slot_instead_of_failing() {
    let dir = tempfile::tempdir().unwrap();
    let pb = service(dir.path(), true).await;
    // Both register before either has a job, so both are accepted.
    pb.open("r1", request(FILE, true)).unwrap();
    pb.open("r2", request(OTHER, true)).unwrap();
    while !matches!(
        pb.render_status("r1").await.unwrap(),
        RenderStatus::Rendering { .. }
    ) {
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    // The only slot is r1's: r2 waits, and keeps asking.
    for _ in 0..200 {
        match pb.render_status("r2").await.unwrap() {
            RenderStatus::Preparing => tokio::time::sleep(Duration::from_millis(10)).await,
            RenderStatus::Waiting => return,
            other => panic!("unexpected {other:?}"),
        }
    }
    panic!("r2 never reported waiting");
}
