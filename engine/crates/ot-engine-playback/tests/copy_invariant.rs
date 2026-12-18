//! The seek invariant of the copy route (`hls_copy`), against the pinned ffmpeg: whatever the
//! container, a job restarted at any segment writes the same timeline as a run from 0.
//!
//! The source has an irregular GOP (keyframes forced at odd times), so the plan's segments are not
//! `n·seg` long. For an H.264 stream in MP4, Matroska, MPEG-TS and MPEG-TS that starts at 10 s
//! (broadcast streams do), the keyframe scan gives the plan; then a run from 0 and a run from each
//! segment are cut by the [`Splitter`] and
//! - every segment of both runs starts at its planned time within one millisecond, on a sync
//!   sample, however the demuxer seeked;
//! - the restarted init equals the first run's;
//! - `init + the segments of run 0 before the restart + the restart's segments` decodes with no
//!   error.
//!
//! The scan and every job run through the engine's own backend, the sandboxed ffmpeg child; only
//! the sources are made by a plain ffmpeg. The binary is the pinned build's `test` profile
//! (`scripts/engine/engine-test-ffmpeg.sh`; the image's own ffmpeg has no `lavfi` to make the sources
//! with), named by `OT_ENGINE_TEST_FFMPEG`; a missing binary fails the test.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::time::Duration;

use mp4_atom::{Buf as _, DecodeMaybe as _, FourCC, Header, Moof, Moov};
use ot_engine_audio::ffmpeg::args::PLAYBACK_TIMELINE_ORIGIN_S as TIMELINE_ORIGIN_S;
use ot_engine_audio::ffmpeg::args::PlaybackPipeline;
use ot_engine_audio::ffmpeg::runner::{Runner, RunnerSettings};
use ot_engine_audio::source::HttpTimeouts;
use ot_engine_audio::ssrf::SsrfPolicy;
use ot_engine_playback::backend::{ChildOutput, JobLimits, MediaBackend as _};
use ot_engine_playback::child::ChildBackend;
use ot_engine_playback::keyframes::KeyframeScan;
use ot_engine_playback::playlist::SegmentPlan;
use ot_engine_playback::rendition::{Rendition, Route};
use ot_engine_playback::splitter::{Init, Piece, SplitLimits, Splitter};
use tokio::io::AsyncReadExt as _;

const DURATION: f64 = 40.0;
const TARGET_S: f64 = 3.0;
/// Forced keyframes: irregular on purpose.
const KEYFRAMES: &str = "0,3.2,4.9,11.7,12.4,20.1,21,27.3,35.5";
const LIMITS: SplitLimits = SplitLimits {
    max_box_bytes: 64 << 20,
    max_segment_bytes: 64 << 20,
};

fn ffmpeg() -> PathBuf {
    let path = PathBuf::from(
        std::env::var("OT_ENGINE_TEST_FFMPEG").unwrap_or_else(|_| "/opt/ffmpeg/bin/ffmpeg".into()),
    );
    assert!(
        path.is_file(),
        "the pinned test ffmpeg is required at {}: set OT_ENGINE_TEST_FFMPEG to `scripts/engine/engine-test-ffmpeg.sh`'s output",
        path.display()
    );
    path
}

fn command() -> Command {
    let program = ffmpeg();
    let mut c = Command::new(&program);
    if let Some(lib) = program
        .parent()
        .and_then(Path::parent)
        .map(|p| p.join("lib"))
    {
        c.env("LD_LIBRARY_PATH", lib);
    }
    c.args(["-nostdin", "-hide_banner", "-loglevel", "error"]);
    c
}

fn run(args: &[String]) -> Vec<u8> {
    let out = command().args(args).stdin(Stdio::null()).output().unwrap();
    assert!(
        out.status.success(),
        "ffmpeg {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    out.stdout
}

fn strings(items: &[&str]) -> Vec<String> {
    items.iter().map(|s| (*s).to_owned()).collect()
}

/// The irregular-GOP H.264 + AAC master, then a copy of it in `container` (extra output args).
fn make_source(dir: &Path, name: &str, extra: &[&str]) -> PathBuf {
    let master = dir.join("master.mp4");
    if !master.exists() {
        let mut args = strings(&["-f", "lavfi", "-i"]);
        args.push(format!("testsrc2=size=320x240:rate=30:duration={DURATION}"));
        args.extend(strings(&["-f", "lavfi", "-i"]));
        args.push(format!(
            "sine=frequency=440:sample_rate=44100:duration={DURATION}"
        ));
        args.extend(strings(&[
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-bf",
            "2",
            "-force_key_frames",
            KEYFRAMES,
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            "-shortest",
            "-y",
        ]));
        args.push(master.to_string_lossy().into_owned());
        run(&args);
    }
    if name == "master.mp4" {
        return master;
    }
    let path = dir.join(name);
    let mut args = strings(&["-i"]);
    args.push(master.to_string_lossy().into_owned());
    args.extend(strings(&["-c", "copy"]));
    args.extend(extra.iter().map(|s| (*s).to_owned()));
    args.push("-y".into());
    args.push(path.to_string_lossy().into_owned());
    run(&args);
    path
}

/// The backend the engine serves with: the pinned ffmpeg in the sandbox.
fn backend(dir: &Path) -> ChildBackend {
    let runner = Runner::new(RunnerSettings {
        ffmpeg: ffmpeg(),
        input_spool_dir: dir.join("input"),
        input_spool_max_bytes: 1 << 30,
        output_dir: dir.join("output"),
        read_chunk_bytes: 1 << 20,
        reap_grace: Duration::from_secs(2),
        max_concurrent: 2,
    });
    let http = HttpTimeouts {
        connect: Duration::from_secs(1),
        read: Duration::from_secs(1),
        total: Duration::from_secs(1),
        max_retries: 0,
    };
    ChildBackend::new(
        Arc::new(runner),
        Arc::new(SsrfPolicy::new(Vec::<String>::new(), false)),
        http,
    )
}

const JOB_LIMITS: JobLimits = JobLimits {
    cpu_seconds: 120,
    address_space_mib: 3072,
    nice: 10,
};

async fn read_all(mut output: ChildOutput) -> Vec<u8> {
    let mut bytes = Vec::new();
    output.read_to_end(&mut bytes).await.unwrap();
    bytes
}

async fn scan(source: &Path) -> SegmentPlan {
    let backend = backend(source.parent().unwrap());
    let stream = read_all(backend.scan_keyframes(source, JOB_LIMITS).await.unwrap()).await;
    let mut s = KeyframeScan::new(TARGET_S, LIMITS.max_box_bytes);
    for chunk in stream.chunks(4096) {
        s.push(chunk).unwrap();
    }
    SegmentPlan::from_keyframes(DURATION, &s.finish().unwrap(), None).unwrap()
}

async fn job(source: &Path, plan: &SegmentPlan, start: u32) -> Vec<Piece> {
    let backend = backend(source.parent().unwrap());
    let rendition = Rendition {
        route: Route::Copy,
        audio_stream: 0,
        max_height: 360,
        pipeline: PlaybackPipeline::Cpu,
    };
    let spec = rendition.job(plan, start, 2);
    let stream = read_all(backend.start(source, &spec, JOB_LIMITS).await.unwrap()).await;
    let mut s = Splitter::new(plan.clone(), LIMITS, start);
    let mut pieces = Vec::new();
    for chunk in stream.chunks(65536) {
        pieces.extend(s.push(chunk).unwrap());
    }
    pieces.extend(s.finish().unwrap());
    pieces
}

struct Track {
    id: u32,
    timescale: u32,
    video: bool,
}

fn tracks(init: &[u8]) -> Vec<Track> {
    let mut view = init;
    while view.has_remaining() {
        let mut peek = view;
        let h = Header::decode_maybe(&mut peek).unwrap().unwrap();
        let len = (view.remaining() - peek.remaining()) + h.size.unwrap();
        if h.kind == FourCC::new(b"moov") {
            let moov = Moov::decode_maybe(&mut &view[..len]).unwrap().unwrap();
            return moov
                .trak
                .iter()
                .map(|t| Track {
                    id: t.tkhd.track_id,
                    timescale: t.mdia.mdhd.timescale,
                    video: t.mdia.hdlr.handler == FourCC::new(b"vide"),
                })
                .collect();
        }
        view = &view[len..];
    }
    panic!("no moov")
}

/// The first video fragment of a segment: its start (seconds, origin removed) and sample flags.
fn first_video(segment: &[u8], tracks: &[Track]) -> (f64, u32) {
    let moof = Moof::decode_maybe(&mut &segment[..]).unwrap().unwrap();
    let traf = moof
        .traf
        .iter()
        .find(|t| tracks.iter().any(|k| k.id == t.tfhd.track_id && k.video))
        .unwrap();
    let t = tracks.iter().find(|t| t.id == traf.tfhd.track_id).unwrap();
    let start = traf.tfdt.as_ref().unwrap().base_media_decode_time as f64 / f64::from(t.timescale)
        - TIMELINE_ORIGIN_S as f64;
    let flags = traf
        .trun
        .first()
        .and_then(|r| r.samples.iter().next())
        .and_then(|e| e.flags)
        .or(traf.tfhd.default_sample_flags)
        .unwrap();
    (start, flags)
}

fn init_of(pieces: &[Piece]) -> &Init {
    match pieces.first() {
        Some(Piece::Init(i)) => i,
        other => panic!("no init first: {other:?}"),
    }
}

fn segments(pieces: &[Piece]) -> Vec<(u32, &[u8])> {
    pieces
        .iter()
        .filter_map(|p| match p {
            Piece::Segment { n, bytes } => Some((*n, bytes.as_slice())),
            Piece::Init(_) => None,
        })
        .collect()
}

fn decodes_cleanly(dir: &Path, bytes: &[u8]) {
    let path = dir.join("spliced.mp4");
    std::fs::write(&path, bytes).unwrap();
    let out = command()
        .args(["-v", "error", "-i"])
        .arg(&path)
        .args(["-f", "null", "-"])
        .output()
        .unwrap();
    assert!(
        out.status.success() && out.stderr.is_empty(),
        "the spliced stream does not decode cleanly: {}",
        String::from_utf8_lossy(&out.stderr)
    );
}

fn check_start(plan: &SegmentPlan, tracks: &[Track], n: u32, bytes: &[u8], run: &str) {
    let (start, flags) = first_video(bytes, tracks);
    assert!(
        (start - plan.start_s(n)).abs() < 1e-3,
        "{run} segment {n}: starts at {start}, planned {}",
        plan.start_s(n)
    );
    assert_eq!(
        flags & 0x0001_0000,
        0,
        "{run} segment {n}: not a sync sample"
    );
}

async fn check(source: &Path, dir: &Path) {
    let plan = scan(source).await;
    assert!(plan.count() >= 5, "plan of {} segments", plan.count());
    let from0 = job(source, &plan, 0).await;
    let tracks = tracks(&init_of(&from0).bytes);
    let seg0 = segments(&from0);
    assert_eq!(
        seg0.iter().map(|s| s.0).collect::<Vec<_>>(),
        (0..plan.count()).collect::<Vec<_>>()
    );
    for (n, bytes) in &seg0 {
        check_start(&plan, &tracks, *n, bytes, "run 0");
    }
    for restart in 1..plan.count() {
        let run = job(source, &plan, restart).await;
        assert_eq!(
            init_of(&run).sample_descriptions,
            init_of(&from0).sample_descriptions,
            "the init restarted at {restart} differs"
        );
        let segs = segments(&run);
        assert_eq!(
            segs.iter().map(|s| s.0).collect::<Vec<_>>(),
            (restart..plan.count()).collect::<Vec<_>>(),
            "segments of the run restarted at {restart}"
        );
        for (n, bytes) in &segs {
            check_start(&plan, &tracks, *n, bytes, &format!("restart {restart}"));
        }
        let mut spliced = init_of(&from0).bytes.clone();
        for (n, bytes) in &seg0 {
            if *n < restart {
                spliced.extend_from_slice(bytes);
            }
        }
        for (_, bytes) in &segs {
            spliced.extend_from_slice(bytes);
        }
        decodes_cleanly(dir, &spliced);
    }
}

#[tokio::test]
async fn mp4_copy_segments_splice_after_a_restart() {
    let dir = tempfile::tempdir().unwrap();
    let src = make_source(dir.path(), "master.mp4", &[]);
    check(&src, dir.path()).await;
}

#[tokio::test]
async fn matroska_copy_segments_splice_after_a_restart() {
    let dir = tempfile::tempdir().unwrap();
    let src = make_source(dir.path(), "source.mkv", &[]);
    check(&src, dir.path()).await;
}

#[tokio::test]
async fn mpegts_copy_segments_splice_after_a_restart() {
    let dir = tempfile::tempdir().unwrap();
    let src = make_source(dir.path(), "source.ts", &["-f", "mpegts"]);
    check(&src, dir.path()).await;
}

#[tokio::test]
async fn a_transport_stream_that_starts_at_ten_seconds_splices_after_a_restart() {
    let dir = tempfile::tempdir().unwrap();
    let src = make_source(
        dir.path(),
        "late.ts",
        &["-output_ts_offset", "10", "-f", "mpegts"],
    );
    check(&src, dir.path()).await;
}
