//! The copy route (`hls_copy`) without a real ffmpeg: the keyframe scan, the plan it makes, the
//! argv, and a session that copies when it can and transcodes when it cannot (plan route 2).
//! `tests/copy_invariant.rs` runs the same route against the pinned ffmpeg.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::ffi::OsString;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use ot_engine_playback::argv::{
    Encoder, EncoderPolicy, JobArgs, Rendition, Route, job_args, scan_args,
};
use ot_engine_playback::backend::{
    BackendError, ChildOutput, JobLimits, MediaBackend, Probe, VideoCodec,
};
use ot_engine_playback::cache::FileKey;
use ot_engine_playback::keyframes::KeyframeScan;
use ot_engine_playback::playlist::SegmentPlan;
use ot_engine_playback::service::{OpenRequest, Playback};
use ot_engine_playback::settings::PlaybackSettings;
use tokio::io::AsyncWriteExt as _;

/// 11 s, one fragment per 2 s from 1 s on (`tests/splitter.rs` says how it was recorded).
const VIDEO: &[u8] = include_bytes!("fixtures/video_seg2_11s.mp4");
const FILE: &str = "0b9e9c1c-6f3e-4c43-9a43-5b1f8d1d0a01";

fn strings(items: &[OsString]) -> Vec<String> {
    items
        .iter()
        .map(|s| s.to_string_lossy().into_owned())
        .collect()
}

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

#[test]
fn the_scan_argv_copies_video_packets_on_the_absolute_timeline() {
    let a = scan_args();
    assert_eq!(strings(&a.input_options), ["-threads", "1", "-copyts"]);
    assert_eq!(
        strings(&a.output_options).join(" "),
        "-map 0:v:0 -c:v copy -an -sn -dn -avoid_negative_ts disabled \
-f mp4 -movflags +frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont"
    );
}

#[test]
fn the_copy_argv_keeps_the_video_seeks_by_timestamp_and_tags_hevc() {
    let plan = SegmentPlan::from_keyframes(20.0, &[10.5, 13.7, 25.0], Some("hvc1")).unwrap();
    let r = Rendition {
        route: Route::Copy,
        audio_stream: 1,
        max_height: 720,
        encoder: Encoder::Cpu,
    };
    let from_start = job_args(&r, &plan, 0, 2);
    assert_eq!(
        strings(&from_start.input_options),
        ["-threads", "2", "-copyts"]
    );
    let restart = job_args(&r, &plan, 1, 2);
    assert_eq!(
        strings(&restart.input_options),
        [
            "-threads",
            "2",
            "-copyts",
            "-seek_timestamp",
            "1",
            "-ss",
            "13.690"
        ],
        "a hundredth before the keyframe, in the source's own time"
    );
    assert_eq!(
        strings(&restart.output_options).join(" "),
        "-map 0:v:0 -map 0:a:1? -sn -dn -map_metadata -1 -map_chapters -1 \
-c:v copy -tag:v hvc1 -threads 2 -c:a aac -aac_coder fast -b:a 128k -ac 2 -ar 48000 \
-avoid_negative_ts disabled \
-f mp4 -movflags +frag_keyframe+empty_moov+default_base_moof+skip_sidx+skip_trailer+frag_discont"
    );
    let untagged = SegmentPlan::from_keyframes(20.0, &[10.5, 13.7], None).unwrap();
    assert!(!strings(&job_args(&r, &untagged, 1, 2).output_options).contains(&"-tag:v".into()));
}

/// A child that replays the fixture at once, whatever it was asked: the scan and a job read the
/// same recorded stream, whose fragments sit on a 2 s grid starting at 1 s.
struct Fake {
    codec: Option<VideoCodec>,
    args: Mutex<Vec<JobArgs>>,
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
            video_codec: self.codec,
            audio_streams: 1,
        })
    }

    async fn start(
        &self,
        _: &Path,
        args: &JobArgs,
        _: JobLimits,
    ) -> Result<ChildOutput, BackendError> {
        self.args.lock().unwrap().push(args.clone());
        let (reader, mut writer) = tokio::io::duplex(VIDEO.len() + 1);
        writer.write_all(VIDEO).await.unwrap();
        Ok(Box::new(reader))
    }
}

fn settings(dir: &Path, copy_max_segment_s: u32) -> PlaybackSettings {
    PlaybackSettings {
        cache_dir: dir.to_owned(),
        cache_max_bytes: 1 << 30,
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
    }
}

async fn service(
    dir: &Path,
    codec: Option<VideoCodec>,
    copy_max_segment_s: u32,
) -> (Arc<Playback>, Arc<Fake>) {
    let fake = Arc::new(Fake {
        codec,
        args: Mutex::new(Vec::new()),
    });
    let backend: Arc<dyn MediaBackend> = fake.clone();
    (
        Arc::new(
            Playback::new(settings(dir, copy_max_segment_s), backend)
                .await
                .unwrap(),
        ),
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
            encoder: Encoder::Cpu,
        },
        encoder: EncoderPolicy::Cpu,
        render: false,
    }
}

fn started_with(fake: &Fake, option: &str) -> bool {
    fake.args
        .lock()
        .unwrap()
        .iter()
        .any(|a| strings(&a.output_options).iter().any(|o| o == option))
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
    assert!(started_with(&fake, "-an"), "the keyframe scan ran");
    assert!(
        started_with(&fake, "copy") && !started_with(&fake, "libx264"),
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
    assert!(
        !started_with(&fake, "-an"),
        "no scan for a codec that cannot be copied"
    );
    assert!(started_with(&fake, "libx264"));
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
    assert!(started_with(&fake, "-an"), "the scan ran and was refused");
    assert!(started_with(&fake, "libx264"));
}
