//! The seek invariant of plan section 3.4, against the pinned ffmpeg (plan section 9, "engine
//! invariant"): a job restarted at segment `n` with input `-ss n·seg` and `-output_ts_offset n·seg`
//! must produce segments that splice onto a run from 0. (The plan's flags alone failed this test:
//! the restarted run's `tfdt` started at 0 again; `Recipe::playback` says what fixed it.)
//!
//! For an H.264 MP4, an MPEG-4 Part 2 AVI and an audio-only file, a run from 0 and a run from
//! segment 5 are cut by the [`Splitter`]; then
//! - the first fragment of segment `n` starts at `n·seg` within one frame (video) or one audio
//!   fragment (85 ms, see `Recipe::playback`);
//! - every video segment starts on a sync sample;
//! - the restarted run's init has the same sample descriptions as the first run's;
//! - `init + segments 0..4 of run 0 + segments 5.. of run 5` decodes with no error;
//! - audio and video of a run's first segment start within 50 ms of each other (within 0.1 s,
//!   hls.js's `maxBufferHole`, for every other segment).
//!
//! Every job and probe runs through [`ChildBackend`], the pinned ffmpeg in `ot-engine-audio`'s
//! sandbox, as the engine runs it; only the fixtures and the final decode check run ffmpeg directly. The binary is the pinned build's `test` profile
//! (`scripts/engine-test-ffmpeg.sh`; the image's own ffmpeg has no `lavfi` to make the fixtures
//! with), named by `OT_ENGINE_TEST_FFMPEG` as in `ot-engine-audio`'s tests; a missing binary
//! fails the test rather than skipping it.
//!
//! The GPU leg runs the same check for each card pipeline (`PlaybackPipeline`) the GPU ffmpeg
//! can run, in the sandbox's GPU profile, only with `OT_PLAYBACK_REQUIRE_GPU=1`, and then it
//! fails rather than skips without NVENC; it refuses a `CUDA_VISIBLE_DEVICES` that names GPU 0.
//! Its jobs run `OT_ENGINE_TEST_GPU_FFMPEG` (default: the same binary, whose `test` profile
//! carries NVENC and NVDEC like the image's; another build, such as a minimal one without
//! `lavfi`, can only run jobs, not make fixtures):
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_PLAYBACK_REQUIRE_GPU=1 \
//!     OT_ENGINE_TEST_GPU_FFMPEG=<ffmpeg with nvenc> cargo test -p ot-engine-playback \
//!     --test invariant gpu -- --nocapture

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
use ot_engine_audio::ffmpeg::verify::hardware;
use ot_engine_audio::source::HttpTimeouts;
use ot_engine_audio::ssrf::SsrfPolicy;
use ot_engine_playback::backend::{JobLimits, MediaBackend as _};
use ot_engine_playback::child::ChildBackend;
use ot_engine_playback::playlist::SegmentPlan;
use ot_engine_playback::rendition::{Rendition, Route};
use ot_engine_playback::splitter::{Piece, SplitLimits, Splitter};
use tokio::io::AsyncReadExt as _;

const SEG: u32 = 2;
const RESTART: u32 = 5;
const DURATION: f64 = 14.0;

fn ffmpeg() -> PathBuf {
    let path = PathBuf::from(
        std::env::var("OT_ENGINE_TEST_FFMPEG").unwrap_or_else(|_| "/opt/ffmpeg/bin/ffmpeg".into()),
    );
    assert!(
        path.is_file(),
        "the pinned test ffmpeg is required at {}: set OT_ENGINE_TEST_FFMPEG to `scripts/engine-test-ffmpeg.sh`'s output",
        path.display()
    );
    path
}

fn command(program: &Path) -> Command {
    let mut c = Command::new(program);
    if let Some(lib) = program
        .parent()
        .and_then(Path::parent)
        .map(|p| p.join("lib"))
    {
        c.env("LD_LIBRARY_PATH", lib);
    }
    c
}

fn run(args: &[&str]) -> Vec<u8> {
    let out = command(&ffmpeg())
        .args(["-nostdin", "-hide_banner", "-loglevel", "error"])
        .args(args)
        .stdin(Stdio::null())
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "ffmpeg {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    out.stdout
}

fn make_source(dir: &Path, name: &str, video: Option<&str>, codecs: &[&str]) -> PathBuf {
    let path = dir.join(name);
    let duration = DURATION.to_string();
    let mut args: Vec<String> = Vec::new();
    if let Some(v) = video {
        args.extend(["-f", "lavfi", "-i"].map(String::from));
        args.push(format!("testsrc2={v}:duration={duration}"));
    }
    args.extend(["-f", "lavfi", "-i"].map(String::from));
    args.push(format!(
        "sine=frequency=440:sample_rate=44100:duration={duration}"
    ));
    args.extend(codecs.iter().map(|s| (*s).to_owned()));
    args.extend(["-shortest", "-y"].map(String::from));
    args.push(path.to_string_lossy().into_owned());
    let refs: Vec<&str> = args.iter().map(String::as_str).collect();
    run(&refs);
    path
}

/// The ffmpeg of the GPU leg's jobs.
fn gpu_ffmpeg() -> PathBuf {
    std::env::var("OT_ENGINE_TEST_GPU_FFMPEG").map_or_else(|_| ffmpeg(), PathBuf::from)
}

fn runner(dir: &Path, binary: PathBuf) -> Runner {
    Runner::new(RunnerSettings {
        ffmpeg: binary,
        input_spool_dir: dir.join("input"),
        input_spool_max_bytes: 1 << 30,
        output_dir: dir.join("output"),
        read_chunk_bytes: 1 << 20,
        reap_grace: Duration::from_secs(2),
        max_concurrent: 2,
    })
}

/// The backend the engine serves with: `binary` in the sandbox.
fn backend(dir: &Path, binary: PathBuf) -> ChildBackend {
    let runner = runner(dir, binary);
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

/// One job's stdout from `start`, through the sandboxed child, cut into pieces.
async fn job(source: &Path, route: Route, pipeline: PlaybackPipeline, start: u32) -> Vec<Piece> {
    let dir = source.parent().unwrap();
    let binary = if pipeline.uses_gpu() {
        gpu_ffmpeg()
    } else {
        ffmpeg()
    };
    let backend = backend(dir, binary);
    let probe = backend.probe(source).await.unwrap();
    assert!((probe.duration_s - DURATION).abs() < 0.2, "{probe:?}");
    let rendition = Rendition {
        route,
        audio_stream: 0,
        max_height: 360,
        pipeline,
    };
    let plan = SegmentPlan::new(DURATION, SEG).unwrap();
    let spec = rendition.job(&plan, start, 2);
    let limits = JobLimits {
        cpu_seconds: 300,
        // The playback defaults: `address_space_mib`, `gpu_address_space_mib`.
        address_space_mib: if pipeline.uses_gpu() { 16384 } else { 3072 },
        nice: 10,
    };
    let mut output = backend.start(source, &spec, limits).await.unwrap();
    let mut stream = Vec::new();
    output.read_to_end(&mut stream).await.unwrap();
    let limits = SplitLimits {
        max_box_bytes: 64 << 20,
        max_segment_bytes: 64 << 20,
    };
    let mut s = Splitter::new(plan, limits, start);
    let mut pieces = s.push(&stream).unwrap();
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

/// The first `moof` of a segment: (track id -> start seconds, first-sample flags).
fn first_fragment(segment: &[u8], tracks: &[Track]) -> Vec<(u32, f64, Option<u32>)> {
    let moof = Moof::decode_maybe(&mut &segment[..]).unwrap().unwrap();
    moof.traf
        .iter()
        .map(|traf| {
            let t = tracks.iter().find(|t| t.id == traf.tfhd.track_id).unwrap();
            let start = traf.tfdt.as_ref().unwrap().base_media_decode_time as f64
                / f64::from(t.timescale)
                - TIMELINE_ORIGIN_S as f64;
            let flags = traf
                .trun
                .first()
                .and_then(|r| r.samples.iter().next())
                .and_then(|e| e.flags)
                .or(traf.tfhd.default_sample_flags);
            (traf.tfhd.track_id, start, flags)
        })
        .collect()
}

fn init_of(pieces: &[Piece]) -> &ot_engine_playback::splitter::Init {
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

fn decodes_cleanly(dir: &Path, name: &str, bytes: &[u8]) {
    let path = dir.join(name);
    std::fs::write(&path, bytes).unwrap();
    let out = command(&ffmpeg())
        .args(["-nostdin", "-hide_banner", "-v", "error", "-i"])
        .arg(&path)
        .args(["-f", "null", "-"])
        .output()
        .unwrap();
    assert!(
        out.status.success() && out.stderr.is_empty(),
        "{name} does not decode cleanly: {}",
        String::from_utf8_lossy(&out.stderr)
    );
}

async fn check(source: &Path, route: Route, frame_s: f64, dir: &Path) {
    check_on(source, route, PlaybackPipeline::Cpu, frame_s, dir).await;
}

async fn check_on(
    source: &Path,
    route: Route,
    pipeline: PlaybackPipeline,
    frame_s: f64,
    dir: &Path,
) {
    let from0 = job(source, route, pipeline, 0).await;
    let from5 = job(source, route, pipeline, RESTART).await;
    let tracks = tracks(&init_of(&from0).bytes);
    assert_eq!(
        init_of(&from0).sample_descriptions,
        init_of(&from5).sample_descriptions,
        "the restarted init differs"
    );
    let seg0 = segments(&from0);
    let seg5 = segments(&from5);
    assert_eq!(
        seg0.iter().map(|s| s.0).collect::<Vec<_>>(),
        (0..7).collect::<Vec<_>>()
    );
    assert_eq!(
        seg5.iter().map(|s| s.0).collect::<Vec<_>>(),
        (RESTART..7).collect::<Vec<_>>()
    );
    for (run, segs) in [("run 0", &seg0), ("run 5", &seg5)] {
        for (n, bytes) in segs {
            let starts = first_fragment(bytes, &tracks);
            let want = f64::from(*n * SEG);
            let mut by_kind = (None, None);
            for (id, start, flags) in &starts {
                let t = tracks.iter().find(|t| t.id == *id).unwrap();
                if t.video {
                    assert!(
                        (start - want).abs() <= frame_s + 1e-6,
                        "{run} seg {n}: video tfdt {start} != {want}"
                    );
                    let flags = flags.unwrap_or_else(|| panic!("{run} seg {n}: no sample flags"));
                    assert_eq!(
                        flags & 0x0001_0000,
                        0,
                        "{run} seg {n}: first video sample is not a sync sample"
                    );
                    by_kind.0 = Some(*start);
                } else {
                    by_kind.1 = Some(*start);
                }
            }
            if route == Route::Audio {
                let a = by_kind.1.unwrap();
                assert!(
                    (a - want).abs() <= 0.086,
                    "{run} seg {n}: audio tfdt {a} != {want}"
                );
            }
            if let (Some(v), Some(a)) = by_kind {
                // Where a run starts (the splice point of a seek) audio and video start together;
                // inside a run the muxer's interleave moves the audio of a fragment by up to a
                // few frames, which is contiguous audio, not a hole, and under hls.js's 0.1 s
                // maxBufferHole wherever two runs meet.
                let bound = if *n == segs[0].0 { 0.05 } else { 0.1 };
                assert!(
                    (v - a).abs() < bound,
                    "{run} seg {n}: A/V start skew {} s",
                    v - a
                );
            }
        }
    }
    let mut spliced = init_of(&from0).bytes.clone();
    for (n, bytes) in &seg0 {
        if *n < RESTART {
            spliced.extend_from_slice(bytes);
        }
    }
    for (_, bytes) in &seg5 {
        spliced.extend_from_slice(bytes);
    }
    decodes_cleanly(dir, "spliced.mp4", &spliced);
}

fn h264_source(dir: &Path) -> PathBuf {
    make_source(
        dir,
        "h264.mp4",
        Some("size=640x360:rate=30"),
        &[
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-g",
            "250",
            "-c:a",
            "aac",
        ],
    )
}

#[tokio::test]
async fn h264_mp4_segments_splice_after_a_restart() {
    let dir = tempfile::tempdir().unwrap();
    let src = h264_source(dir.path());
    check(&src, Route::Video, 1.0 / 30.0, dir.path()).await;
}

/// Whether the GPU leg was asked for, refusing GPU 0.
fn gpu_leg() -> bool {
    if std::env::var("OT_PLAYBACK_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_PLAYBACK_REQUIRE_GPU=1 to run the GPU leg");
        return false;
    }
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    assert!(
        !visible.trim().is_empty()
            && visible
                .split(',')
                .all(|c| c.trim() != "0" && c.trim().parse::<u32>().is_ok()),
        "refused: CUDA_VISIBLE_DEVICES={visible:?} must name allowed cards only, never GPU 0"
    );
    true
}

#[tokio::test]
async fn gpu_pipelines_splice_after_a_restart() {
    if !gpu_leg() {
        return;
    }
    let dir = tempfile::tempdir().unwrap();
    let caps = hardware(&runner(dir.path(), gpu_ffmpeg())).await.unwrap();
    assert!(
        caps.h264_nvenc,
        "the GPU ffmpeg has no h264_nvenc: {caps:?}"
    );
    let src = h264_source(dir.path());
    let nvdec = caps.nvdec_decodes("h264");
    let mut ran = Vec::new();
    for (pipeline, possible) in [
        (PlaybackPipeline::CpuNvenc, true),
        (PlaybackPipeline::NvdecNvenc, nvdec),
        (PlaybackPipeline::NvdecX264, nvdec),
        (PlaybackPipeline::Gpu, nvdec && caps.scale_cuda),
    ] {
        if possible {
            check_on(&src, Route::Video, pipeline, 1.0 / 30.0, dir.path()).await;
            ran.push(pipeline.as_str());
        }
    }
    eprintln!("GPU pipelines checked: {ran:?} (capabilities {caps:?})");
}

#[tokio::test]
async fn mpeg4_avi_segments_splice_after_a_restart() {
    let dir = tempfile::tempdir().unwrap();
    let src = make_source(
        dir.path(),
        "mpeg4.avi",
        Some("size=320x240:rate=25"),
        &["-c:v", "mpeg4", "-q:v", "8", "-c:a", "mp2"],
    );
    check(&src, Route::Video, 1.0 / 25.0, dir.path()).await;
}

#[tokio::test]
async fn audio_only_segments_splice_after_a_restart() {
    let dir = tempfile::tempdir().unwrap();
    let src = make_source(dir.path(), "audio.m4a", None, &["-c:a", "aac"]);
    check(&src, Route::Audio, 1024.0 / 48000.0, dir.path()).await;
}

/// A child that exits non-zero without a byte on stdout (an NVENC session that cannot start, an
/// NVDEC refusal) must read as an I/O error: a clean end of stream would look like a finished
/// job with no segments, and the GPU-to-CPU fallback would never see the failure.
#[tokio::test]
async fn a_child_that_fails_reads_as_an_error_not_as_the_end_of_the_stream() {
    let dir = tempfile::tempdir().unwrap();
    let source = dir.path().join("not-media.mp4");
    std::fs::write(&source, vec![7u8; 4096]).unwrap();
    let backend = backend(dir.path(), ffmpeg());
    let rendition = Rendition {
        route: Route::Video,
        audio_stream: 0,
        max_height: 360,
        pipeline: PlaybackPipeline::Cpu,
    };
    let plan = SegmentPlan::new(DURATION, SEG).unwrap();
    let spec = rendition.job(&plan, 0, 2);
    let limits = JobLimits {
        cpu_seconds: 60,
        address_space_mib: 3072,
        nice: 10,
    };
    let mut output = backend.start(&source, &spec, limits).await.unwrap();
    let mut stream = Vec::new();
    let read = output.read_to_end(&mut stream).await;
    let err = read.expect_err("the child failed; the stream must not end cleanly");
    assert!(stream.is_empty(), "{} bytes", stream.len());
    assert!(err.to_string().contains("ffmpeg"), "{err}");
}
