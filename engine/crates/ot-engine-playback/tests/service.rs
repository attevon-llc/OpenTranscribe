//! The session paths over a fake media child that replays a recorded stream through a small
//! pipe, so backpressure is real: busy at `max_sessions`, throttling, idle kill, restart on
//! seek, purge (plan section 9, "engine unit").

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use ot_engine_audio::ffmpeg::args::{PlaybackPipeline, PlaybackSpec};
use ot_engine_playback::backend::{BackendError, ChildOutput, JobLimits, MediaBackend, Probe};
use ot_engine_playback::cache::FileKey;
use ot_engine_playback::metrics::{PlaybackMetrics, SessionPath};
use ot_engine_playback::pipeline::Fallback;
use ot_engine_playback::rendition::{EncoderPolicy, Rendition, Route};
use ot_engine_playback::service::{BusyReason, OpenRequest, Playback, PlaybackError, SessionState};
use ot_engine_playback::settings::PlaybackSettings;
use tokio::io::AsyncWriteExt as _;

/// 11 s, 2 s segments (see tests/splitter.rs for how it was recorded).
const VIDEO: &[u8] = include_bytes!("fixtures/video_seg2_11s.mp4");

const FILE: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a01";
const OTHER: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a02";
const THIRD: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a03";

/// A child that writes the fixture into a 4 KiB pipe; `written` is how far it got.
#[derive(Default)]
struct Fake {
    /// The cache's disk is below the free-space floor.
    disk_full: AtomicBool,
    starts: AtomicUsize,
    written: Arc<AtomicU64>,
    alive: Arc<AtomicUsize>,
    specs: Mutex<Vec<PlaybackSpec>>,
}

struct AliveGuard(Arc<AtomicUsize>);
impl Drop for AliveGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

#[async_trait::async_trait]
impl MediaBackend for Fake {
    async fn fetch(&self, url: &str, dest: &Path, max: u64) -> Result<u64, BackendError> {
        if url.contains("huge") {
            return Err(BackendError::TooLarge);
        }
        assert!(max > 0);
        tokio::fs::write(dest, b"source").await.unwrap();
        Ok(6)
    }

    fn free_bytes(&self, _: &Path) -> std::io::Result<u64> {
        Ok(if self.disk_full.load(Ordering::SeqCst) {
            (1 << 30) - 1
        } else {
            u64::MAX
        })
    }

    async fn probe(&self, _: &Path) -> Result<Probe, BackendError> {
        Ok(Probe {
            duration_s: 11.0,
            has_video: true,
            video_codec: Some(ot_engine_playback::backend::VideoCodec::H264),
            pix_fmt: None,
            resolution: Some((1280, 720)),
            audio_streams: 1,
        })
    }

    async fn start(
        &self,
        _: &Path,
        spec: &PlaybackSpec,
        _: JobLimits,
    ) -> Result<ChildOutput, BackendError> {
        self.starts.fetch_add(1, Ordering::SeqCst);
        self.specs.lock().unwrap().push(*spec);
        let (reader, mut writer) = tokio::io::duplex(4096);
        let written = Arc::clone(&self.written);
        written.store(0, Ordering::SeqCst);
        self.alive.fetch_add(1, Ordering::SeqCst);
        let alive = AliveGuard(Arc::clone(&self.alive));
        tokio::spawn(async move {
            let _alive = alive;
            for chunk in VIDEO.chunks(1024) {
                if writer.write_all(chunk).await.is_err() {
                    return; // the reader is gone: the "child" ends
                }
                written.fetch_add(chunk.len() as u64, Ordering::SeqCst);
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
        gpu_address_space_mib: 16384,
        nice: 10,
    }
}

fn request(file: &str, url: &str) -> OpenRequest {
    OpenRequest {
        file: FileKey::parse(file).unwrap(),
        source_url: url.to_owned(),
        rendition: Rendition {
            route: Route::Video,
            audio_stream: 0,
            max_height: 720,
            pipeline: PlaybackPipeline::Cpu,
        },
        encoder: EncoderPolicy::Cpu,
        render: false,
    }
}

async fn service(dir: &Path) -> (Arc<Playback>, Arc<Fake>) {
    let fake = Arc::new(Fake::default());
    let backend: Arc<dyn MediaBackend> = fake.clone();
    (
        Arc::new(Playback::new(settings(dir), backend).unwrap()),
        fake,
    )
}

/// Lets the job task run until the pipe and the splitter settle.
async fn settle() {
    for _ in 0..50 {
        tokio::task::yield_now().await;
        tokio::time::sleep(Duration::from_millis(2)).await;
    }
}

#[tokio::test]
async fn a_session_prepares_then_serves_its_playlist_init_and_segments() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, _) = service(dir.path()).await;
    assert_eq!(
        pb.open("s1", request(FILE, "http://src")).unwrap(),
        SessionState::Preparing
    );
    let playlist = pb.playlist("s1").await.unwrap();
    assert!(playlist.contains("seg/5.m4s") && !playlist.contains("seg/6.m4s"));
    assert_eq!(
        pb.open("s1", request(FILE, "http://src")).unwrap(),
        SessionState::Ready { segment_count: 6 },
        "idempotent"
    );
    let init = pb.init("s1").await.unwrap();
    assert_eq!(&std::fs::read(init).unwrap()[4..8], b"ftyp");
    let seg = pb.segment("s1", 0).await.unwrap();
    assert_eq!(&std::fs::read(seg).unwrap()[4..8], b"moof");
    assert_eq!(pb.segment("s1", 6).await, Err(PlaybackError::NotFound));
    assert_eq!(pb.segment("nope", 0).await, Err(PlaybackError::NotFound));
}

#[tokio::test]
async fn a_source_over_the_cap_is_refused_as_too_large() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, _) = service(dir.path()).await;
    pb.open("s1", request(FILE, "http://huge")).unwrap();
    assert_eq!(pb.playlist("s1").await, Err(PlaybackError::TooLarge));
}

#[tokio::test]
async fn the_job_reads_no_further_than_ahead_segments_past_the_viewer() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path()).await;
    pb.open("s1", request(FILE, "http://src")).unwrap();
    pb.segment("s1", 0).await.unwrap();
    settle().await;
    let rendition = std::fs::read_dir(dir.path().join(FILE))
        .unwrap()
        .filter_map(Result::ok)
        .find(|e| e.file_type().unwrap().is_dir())
        .unwrap()
        .path();
    let has = |n: u32| rendition.join(format!("seg-{n}.m4s")).exists();
    // Viewer at 0, ahead 2: the job fills segment 2 at most, so 0 and 1 are complete.
    assert!(has(1));
    assert!(!has(2) && !has(3), "read past the throttle");
    assert!(
        fake.written.load(Ordering::SeqCst) < VIDEO.len() as u64,
        "the child is blocked"
    );
    // The viewer moves on: the job resumes.
    pb.segment("s1", 2).await.unwrap();
    settle().await;
    assert!(has(3));
    assert_eq!(
        fake.starts.load(Ordering::SeqCst),
        1,
        "no restart while within the gap"
    );
}

#[tokio::test]
async fn a_seek_past_the_gap_restarts_the_job_at_the_segment() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path()).await;
    pb.open("s1", request(FILE, "http://src")).unwrap();
    pb.segment("s1", 0).await.unwrap();
    settle().await;
    // The fake replays from 0, so the restarted job files its first fragments at its start.
    let _ = pb.segment("s1", 5).await;
    assert_eq!(fake.starts.load(Ordering::SeqCst), 2);
    let last = *fake.specs.lock().unwrap().last().unwrap();
    assert_eq!(last.start_segment, 5, "restarted at the requested segment");
    assert!(matches!(
        last.video,
        ot_engine_audio::ffmpeg::args::PlaybackVideo::Encode { .. }
    ));
}

#[tokio::test]
async fn sessions_past_max_sessions_jobs_are_busy() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, _) = service(dir.path()).await;
    // Different files: a second session of the same file would be served from the cache.
    for (sid, file) in [("s1", FILE), ("s2", OTHER)] {
        pb.open(sid, request(file, "http://src")).unwrap();
        pb.segment(sid, 0).await.unwrap();
    }
    assert_eq!(pb.status().jobs, 2);
    assert_eq!(
        pb.open("s3", request(THIRD, "http://src")),
        Err(PlaybackError::Busy(BusyReason::Sessions))
    );
    pb.close("s1");
    assert!(pb.open("s3", request(THIRD, "http://src")).is_ok());
}

#[tokio::test]
async fn a_cache_disk_below_its_floor_refuses_new_sessions_and_jobs() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path()).await;
    pb.open("s1", request(FILE, "http://src")).unwrap();
    fake.disk_full.store(true, Ordering::SeqCst);
    assert_eq!(
        pb.open("s2", request(OTHER, "http://src")),
        Err(PlaybackError::Busy(BusyReason::Disk))
    );
    assert_eq!(
        pb.segment("s1", 0).await,
        Err(PlaybackError::Busy(BusyReason::Disk)),
        "no job starts either"
    );
    assert_eq!(fake.starts.load(Ordering::SeqCst), 0);
    fake.disk_full.store(false, Ordering::SeqCst);
    pb.segment("s1", 0).await.unwrap();
    assert!(pb.open("s2", request(OTHER, "http://src")).is_ok());
}

#[tokio::test]
async fn a_second_viewer_of_a_rendition_is_served_from_the_cache() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path()).await;
    pb.open("s1", request(FILE, "http://src")).unwrap();
    let first = pb.segment("s1", 0).await.unwrap();
    pb.open("s2", request(FILE, "http://src")).unwrap();
    assert_eq!(pb.segment("s2", 0).await.unwrap(), first);
    assert_eq!(fake.starts.load(Ordering::SeqCst), 1);
}

#[tokio::test(start_paused = true)]
async fn an_idle_session_loses_its_job_and_later_the_session() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path()).await;
    pb.open("s1", request(FILE, "http://src")).unwrap();
    pb.segment("s1", 0).await.unwrap();
    assert_eq!(fake.alive.load(Ordering::SeqCst), 1);
    tokio::time::advance(Duration::from_secs(31)).await;
    pb.sweep().await.unwrap();
    settle().await;
    assert_eq!(pb.status().jobs, 0);
    assert_eq!(
        fake.alive.load(Ordering::SeqCst),
        0,
        "the child ended with its job"
    );
    assert_eq!(pb.status().sessions, 1);
    tokio::time::advance(Duration::from_secs(300)).await;
    pb.sweep().await.unwrap();
    assert_eq!(pb.status().sessions, 0);
}

#[tokio::test]
async fn a_purge_ends_the_file_s_sessions_and_deletes_its_bytes() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path()).await;
    pb.open("s1", request(FILE, "http://src")).unwrap();
    pb.segment("s1", 0).await.unwrap();
    let file = FileKey::parse(FILE).unwrap();
    pb.purge(&file).await.unwrap();
    settle().await;
    assert!(!dir.path().join(FILE).exists());
    assert_eq!(pb.status().sessions, 0);
    assert_eq!(fake.alive.load(Ordering::SeqCst), 0);
    assert_eq!(pb.segment("s1", 0).await, Err(PlaybackError::NotFound));
}

#[tokio::test(start_paused = true)]
async fn the_sweeper_ticks_until_stopped() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, _) = service(dir.path()).await;
    pb.open("s1", request(FILE, "http://src")).unwrap();
    pb.segment("s1", 0).await.unwrap();
    let (stop_tx, stop_rx) = tokio::sync::oneshot::channel::<()>();
    let sweeper = tokio::spawn(Arc::clone(&pb).run_sweeper(async {
        let _ = stop_rx.await;
    }));
    tokio::time::sleep(Duration::from_secs(400)).await;
    assert_eq!(
        pb.status().sessions,
        0,
        "forgotten by the sweeper after its TTL"
    );
    stop_tx.send(()).unwrap();
    tokio::time::timeout(Duration::from_secs(1), sweeper)
        .await
        .unwrap()
        .unwrap();
}

/// Records what the service reports, in order.
#[derive(Debug, Default)]
struct Recorded(Mutex<Vec<String>>);

impl Recorded {
    fn push(&self, event: String) {
        self.0.lock().unwrap().push(event);
    }
}

impl PlaybackMetrics for Recorded {
    fn session(&self, path: SessionPath) {
        self.push(format!("session {path:?}"));
    }
    fn restart(&self) {
        self.push("restart".into());
    }
    fn init_mismatch(&self) {
        self.push("init mismatch".into());
    }
    fn cache_request(&self, hit: bool) {
        self.push(format!("cache hit={hit}"));
    }
    fn evicted(&self, files: u64) {
        self.push(format!("evicted {files}"));
    }
    fn refused(&self, reason: BusyReason) {
        self.push(format!("refused {}", reason.as_str()));
    }
    fn gpu_fallback(&self, reason: Fallback) {
        self.push(format!("fallback {}", reason.as_str()));
    }
}

#[tokio::test]
async fn the_service_reports_sessions_cache_results_restarts_refusals_and_evictions() {
    let dir = tempfile::tempdir().unwrap();
    let fake = Arc::new(Fake::default());
    let recorded = Arc::new(Recorded::default());
    let pb = Arc::new(
        Playback::new(settings(dir.path()), fake.clone())
            .unwrap()
            .with_metrics(recorded.clone()),
    );
    pb.open("s1", request(FILE, "http://src")).unwrap();
    pb.segment("s1", 0).await.unwrap();
    pb.segment("s1", 0).await.unwrap();
    let _ = pb.segment("s1", 5).await;
    fake.disk_full.store(true, Ordering::SeqCst);
    assert!(pb.open("s2", request(OTHER, "http://src")).is_err());
    pb.close("s1");
    pb.sweep().await.unwrap();
    assert_eq!(
        *recorded.0.lock().unwrap(),
        [
            "session Cpu",
            "cache hit=false",
            "cache hit=true",
            "cache hit=false",
            "restart",
            "refused disk",
            "evicted 0",
        ]
    );
}
