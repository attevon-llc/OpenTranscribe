//! The copy route (`hls_copy`) without a real ffmpeg: the keyframe scan, the plan it makes, the
//! argv, and a session that copies when it can and transcodes when it cannot (plan route 2).
//! `tests/copy_invariant.rs` runs the same route against the pinned ffmpeg.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use ot_engine_audio::ffmpeg::args::{PlaybackPipeline, PlaybackSpec, PlaybackVideo};
use ot_engine_playback::backend::{
    BackendError, ChildOutput, JobLimits, MediaBackend, Probe, VideoCodec,
};
use ot_engine_playback::cache::FileKey;
use ot_engine_playback::keyframes::KeyframeScan;
use ot_engine_playback::playlist::SegmentPlan;
use ot_engine_playback::rendition::{EncoderPolicy, Rendition, Route};
use ot_engine_playback::service::{OpenRequest, Playback};
use ot_engine_playback::settings::PlaybackSettings;
use tokio::io::AsyncWriteExt as _;

/// 11 s, one fragment per 2 s from 1 s on (`tests/splitter.rs` says how it was recorded).
const VIDEO: &[u8] = include_bytes!("fixtures/video_seg2_11s.mp4");
const FILE: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a01";

fn scan(target_s: f64) -> Vec<f64> {
    let mut s = KeyframeScan::new(target_s, 64 << 20);
    for chunk in VIDEO.chunks(777) {
        s.push(chunk).unwrap();
    }
    s.finish().unwrap()
}

#[test]
fn the_scan_keeps_the_first_keyframe_and_every_one_a_target_after_the_last_boundary() {
    assert_eq!(scan(2.0), [1.0, 3.0, 5.0, 7.0, 9.0, 11.0]);
    assert_eq!(
        scan(5.0),
        [1.0, 7.0],
        "5 s is first reached at the keyframe 6 s on"
    );
    assert_eq!(
        scan(100.0),
        [1.0],
        "a source with one long GOP is one segment"
    );
}

#[test]
fn a_scan_of_something_that_is_not_fragmented_mp4_fails() {
    let mut s = KeyframeScan::new(2.0, 64 << 20);
    assert!(s.push(&[0u8; 64]).is_err());
    let empty = KeyframeScan::new(2.0, 64 << 20);
    assert!(empty.finish().is_err(), "no fragment at all");
    let mut truncated = KeyframeScan::new(2.0, 64 << 20);
    truncated.push(&VIDEO[..VIDEO.len() - 5]).unwrap();
    assert!(truncated.finish().is_err());
}

#[test]
fn the_copy_plan_is_relative_to_the_first_keyframe_and_its_segments_are_the_gops() {
    let plan = SegmentPlan::from_keyframes(20.0, &[10.5, 13.7, 25.0], None).unwrap();
    assert_eq!(plan.count(), 3);
    assert_eq!(plan.copy_shift_s(), Some(10.5));
    assert!((plan.start_s(1) - 3.2).abs() < 1e-9);
    assert!((plan.length_s(0).unwrap() - 3.2).abs() < 1e-9);
    assert!((plan.length_s(1).unwrap() - 11.3).abs() < 1e-9);
    assert!((plan.length_s(2).unwrap() - 5.5).abs() < 1e-9);
    assert_eq!(plan.length_s(3), None);
    assert_eq!(plan.bin_of(-0.05), 0);
    assert_eq!(plan.bin_of(3.1), 0);
    assert_eq!(
        plan.bin_of(3.1995),
        1,
        "a keyframe a tick before its boundary"
    );
    assert_eq!(plan.bin_of(14.4), 1);
    assert_eq!(plan.bin_of(14.6), 2);
    assert_eq!(plan.bin_of(99.0), 2);
    assert_eq!(
        plan.copy_seek_s(0),
        None,
        "segment 0 is read from the start"
    );
    assert_eq!(plan.copy_seek_s(2), Some(25.0));
    assert!((plan.longest_s() - 11.3).abs() < 1e-9);
}

#[test]
fn a_copy_plan_needs_increasing_boundaries_inside_the_duration() {
    assert!(SegmentPlan::from_keyframes(20.0, &[], None).is_err());
    assert!(SegmentPlan::from_keyframes(20.0, &[1.0, 1.0], None).is_err());
    assert!(SegmentPlan::from_keyframes(20.0, &[1.0, 0.5], None).is_err());
    assert!(
        SegmentPlan::from_keyframes(5.0, &[1.0, 7.0], None).is_err(),
        "a segment that starts past the end"
    );
    assert!(SegmentPlan::from_keyframes(f64::NAN, &[1.0], None).is_err());
}

#[test]
fn the_playlist_of_a_copy_plan_lists_the_real_gops_and_a_covering_target_duration() {
    let plan = SegmentPlan::from_keyframes(11.0, &[1.0, 7.0], None).unwrap();
    let expected = "#EXTM3U\n\
#EXT-X-VERSION:7\n\
#EXT-X-INDEPENDENT-SEGMENTS\n\
#EXT-X-TARGETDURATION:6\n\
#EXT-X-PLAYLIST-TYPE:VOD\n\
#EXT-X-MAP:URI=\"init.mp4\"\n\
#EXTINF:6,\n\
seg/0.m4s\n\
#EXTINF:5,\n\
seg/1.m4s\n\
#EXT-X-ENDLIST\n";
    assert_eq!(plan.render(), expected);
}

/// A child that replays the fixture at once, whatever it was asked: the scan and a job read the
/// same recorded stream, whose fragments sit on a 2 s grid starting at 1 s.
struct Fake {
    codec: Option<VideoCodec>,
    specs: Mutex<Vec<PlaybackSpec>>,
    scans: AtomicUsize,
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
            video_codec: self.codec,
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
        self.specs.lock().unwrap().push(*spec);
        let (reader, mut writer) = tokio::io::duplex(VIDEO.len() + 1);
        writer.write_all(VIDEO).await.unwrap();
        Ok(Box::new(reader))
    }

    async fn scan_keyframes(&self, _: &Path, _: JobLimits) -> Result<ChildOutput, BackendError> {
        self.scans.fetch_add(1, Ordering::SeqCst);
        let (reader, mut writer) = tokio::io::duplex(VIDEO.len() + 1);
        writer.write_all(VIDEO).await.unwrap();
        Ok(Box::new(reader))
    }
}

fn settings(dir: &Path, copy_max_segment_s: u32) -> PlaybackSettings {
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
        ahead_segments: 20,
        session_idle: Duration::from_secs(30),
        session_ttl: Duration::from_secs(300),
        manifest_wait: Duration::from_secs(5),
        segment_wait: Duration::from_secs(5),
        max_box_bytes: 64 << 20,
        max_segment_bytes: 64 << 20,
        copy_max_segment_s,
        threads_per_session: 1,
        cpu_rt_factor: 3.0,
        address_space_mib: 3072,
        gpu_address_space_mib: 16384,
        nice: 10,
    }
}

async fn service(
    dir: &Path,
    codec: Option<VideoCodec>,
    copy_max_segment_s: u32,
) -> (Arc<Playback>, Arc<Fake>) {
    let fake = Arc::new(Fake {
        codec,
        specs: Mutex::new(Vec::new()),
        scans: AtomicUsize::new(0),
    });
    let backend: Arc<dyn MediaBackend> = fake.clone();
    (
        Arc::new(Playback::new(settings(dir, copy_max_segment_s), backend).unwrap()),
        fake,
    )
}

fn copy_request() -> OpenRequest {
    OpenRequest {
        file: FileKey::parse(FILE).unwrap(),
        source_url: "http://src".into(),
        rendition: Rendition {
            route: Route::Copy,
            audio_stream: 0,
            max_height: 720,
            pipeline: PlaybackPipeline::Cpu,
        },
        encoder: EncoderPolicy::Cpu,
        render: false,
    }
}

fn last_video(fake: &Fake) -> PlaybackVideo {
    fake.specs.lock().unwrap().last().unwrap().video
}

#[tokio::test]
async fn a_copy_session_scans_then_serves_the_sources_own_gops() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path(), Some(VideoCodec::H264), 30).await;
    pb.open("s1", copy_request()).unwrap();
    let playlist = pb.playlist("s1").await.unwrap();
    assert!(playlist.contains("seg/5.m4s") && !playlist.contains("seg/6.m4s"));
    let segment = pb.segment("s1", 2).await.unwrap();
    assert_eq!(&std::fs::read(segment).unwrap()[4..8], b"moof");
    assert_eq!(
        fake.scans.load(Ordering::SeqCst),
        1,
        "the keyframe scan ran once"
    );
    assert!(
        matches!(last_video(&fake), PlaybackVideo::Copy { .. }),
        "the job copies the picture"
    );
}

#[tokio::test]
async fn a_codec_that_cannot_be_copied_is_transcoded_under_the_same_session() {
    let dir = tempfile::tempdir().unwrap();
    let (pb, fake) = service(dir.path(), Some(VideoCodec::Other), 30).await;
    let request = copy_request();
    pb.open("s1", request.clone()).unwrap();
    let playlist = pb.playlist("s1").await.unwrap();
    assert!(playlist.contains("#EXT-X-TARGETDURATION:2") && playlist.contains("seg/5.m4s"));
    pb.segment("s1", 0).await.unwrap();
    assert_eq!(
        fake.scans.load(Ordering::SeqCst),
        0,
        "no scan for a codec that cannot be copied"
    );
    assert!(matches!(
        last_video(&fake),
        PlaybackVideo::Encode {
            pipeline: PlaybackPipeline::Cpu,
            ..
        }
    ));
    pb.open("s1", request).unwrap();
}

#[tokio::test]
async fn keyframes_further_apart_than_the_cap_are_transcoded() {
    let dir = tempfile::tempdir().unwrap();
    // The fixture's GOPs are 2 s; the cap is 1 s.
    let (pb, fake) = service(dir.path(), Some(VideoCodec::H264), 1).await;
    pb.open("s1", copy_request()).unwrap();
    pb.playlist("s1").await.unwrap();
    pb.segment("s1", 0).await.unwrap();
    assert_eq!(
        fake.scans.load(Ordering::SeqCst),
        1,
        "the scan ran and was refused"
    );
    assert!(matches!(last_video(&fake), PlaybackVideo::Encode { .. }));
}
