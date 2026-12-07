//! Probe, thumbnail and playback rendition through the sandboxed ffmpeg child.

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]

mod common;

use std::sync::Arc;
use std::time::Duration;

use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::args::{RenditionSpec, SpanSpec, ThumbnailSpec};
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media::{decode_span, probe, render, thumbnail};
use ot_engine_audio::ffmpeg::runner::Limits;

use common::{MemorySource, Recorder, make};

const LIMITS: Limits = Limits {
    cpu_seconds: 120,
    address_space_mib: 2048,
    wall_clock: Duration::from_secs(120),
    nice: 0,
};

const SPEC: ThumbnailSpec = ThumbnailSpec {
    seek_s: 1.0,
    sample_fps: 2,
    candidates: 20,
    black_percent: 98,
    max_dimension: 1280,
    quality: 75,
};

fn webp_size(bytes: &[u8]) -> (u32, u32) {
    assert_eq!(&bytes[0..4], b"RIFF");
    assert_eq!(&bytes[8..12], b"WEBP");
    // VP8 lossy: frame header after "VP8 " chunk; width/height 14 bits at offsets 26/28.
    assert_eq!(&bytes[12..16], b"VP8 ");
    let w = u32::from(u16::from_le_bytes([bytes[26], bytes[27]]) & 0x3fff);
    let h = u32::from(u16::from_le_bytes([bytes[28], bytes[29]]) & 0x3fff);
    (w, h)
}

#[tokio::test]
async fn a_thumbnail_is_a_webp_scaled_down_never_up_and_black_falls_back() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let big = make(
        "big.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=1920x1080:d=4:r=10",
            "-c:v",
            "libx264",
            "-f",
            "mp4",
        ],
    );
    let image = thumbnail(&runner, Arc::new(MemorySource(big)), &SPEC, LIMITS)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(webp_size(&image), (1280, 720));
    let small = make(
        "small.mkv",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=320x240:d=4:r=10",
            "-c:v",
            "libx264",
            "-f",
            "matroska",
        ],
    );
    let image = thumbnail(&runner, Arc::new(MemorySource(small)), &SPEC, LIMITS)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(webp_size(&image), (320, 240), "never upscaled");
    let black = make(
        "black.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:d=4:r=10",
            "-c:v",
            "libx264",
            "-f",
            "mp4",
        ],
    );
    let image = thumbnail(&runner, Arc::new(MemorySource(black)), &SPEC, LIMITS)
        .await
        .unwrap();
    assert!(
        image.is_some(),
        "all black: the representative frame anyway"
    );
    let audio = make("a.flac", &["-f", "lavfi", "-i", "sine=d=2", "-c:a", "flac"]);
    let none = thumbnail(&runner, Arc::new(MemorySource(audio)), &SPEC, LIMITS)
        .await
        .unwrap();
    assert!(none.is_none(), "audio has no frame");
}

#[tokio::test]
async fn a_rendition_is_audio_only_aac_in_m4a_even_from_a_video_and_downmixes_surround() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    // An AVI (a picture browsers do not decode) with 5.1 audio at 96 kHz.
    let avi = make(
        "in.avi",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=160x120:d=3:r=10",
            "-f",
            "lavfi",
            "-i",
            "sine=d=3:r=96000",
            "-af",
            "pan=5.1|c0=c0|c1=c0|c2=c0|c3=c0|c4=c0|c5=c0",
            "-c:v",
            "mpeg4",
            "-c:a",
            "pcm_s16le",
            "-f",
            "avi",
        ],
    );
    let info = probe(&runner, Arc::new(MemorySource(avi.clone())), LIMITS)
        .await
        .unwrap();
    assert_eq!(info.format_name, "avi");
    let audio = info.audio(0).unwrap();
    assert_eq!((audio.channels, audio.sample_rate), (Some(6), Some(96_000)));
    let spec = RenditionSpec {
        audio_stream: 0,
        bitrate_kbps: 128,
        downmix_to_stereo: audio.channels.is_some_and(|c| c > 2),
        resample_to_48k: audio.sample_rate.is_some_and(|r| r > 48_000),
        max_bytes: 64 << 20,
    };
    let out = render(&runner, Arc::new(MemorySource(avi)), &spec, LIMITS)
        .await
        .unwrap();
    let bytes = std::fs::read(&out).unwrap();
    let moov = bytes.windows(4).position(|w| w == b"moov").unwrap();
    let mdat = bytes.windows(4).position(|w| w == b"mdat").unwrap();
    assert!(moov < mdat, "+faststart");
    let rendered = probe(&runner, Arc::new(MemorySource(bytes)), LIMITS)
        .await
        .unwrap();
    assert!(
        rendered.format_name.starts_with("mov,mp4,m4a"),
        "{}",
        rendered.format_name
    );
    assert_eq!(rendered.major_brand.as_deref(), Some("M4A "));
    assert!(rendered.streams.iter().all(|s| s.kind == StreamKind::Audio));
    let a = rendered.audio(0).unwrap();
    assert_eq!(
        (a.codec.as_str(), a.channels, a.sample_rate),
        ("aac", Some(2), Some(48_000))
    );
    let path = out.to_path_buf();
    drop(out);
    assert!(
        !path.exists(),
        "the rendition is removed when its path drops"
    );
}

#[tokio::test]
async fn probe_and_render_refuse_broken_input_with_the_decode_sentences() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let noise: Vec<u8> = (0..512u32)
        .map(|i| (i.wrapping_mul(2_654_435_761) >> 24) as u8)
        .collect();
    let err = probe(&runner, Arc::new(MemorySource(noise)), LIMITS)
        .await
        .unwrap_err();
    assert!(matches!(err, DecodeError::Corrupt), "{err:?}");
    let err = probe(&runner, Arc::new(MemorySource(Vec::new())), LIMITS)
        .await
        .unwrap_err();
    assert!(matches!(err, DecodeError::EmptyInput), "{err:?}");
    let silent = make(
        "silent.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:d=1",
            "-c:v",
            "libx264",
        ],
    );
    let spec = RenditionSpec {
        audio_stream: 0,
        bitrate_kbps: 128,
        downmix_to_stereo: false,
        resample_to_48k: false,
        max_bytes: 1 << 20,
    };
    let err = render(&runner, Arc::new(MemorySource(silent)), &spec, LIMITS)
        .await
        .unwrap_err();
    assert!(matches!(err, DecodeError::NoAudioStream), "{err:?}");
}

/// Runs the pinned ffmpeg or ffprobe from the same prefix (test setup, outside the sandbox).
fn pinned(tool: &str, args: &[&str]) -> Vec<u8> {
    let ffmpeg = common::ffmpeg();
    let prefix = ffmpeg.parent().unwrap().parent().unwrap();
    let out = std::process::Command::new(prefix.join("bin").join(tool))
        .args(args)
        .env("LD_LIBRARY_PATH", prefix.join("lib"))
        .output()
        .unwrap();
    assert!(out.status.success(), "{tool} {args:?}: {out:?}");
    out.stdout
}

#[tokio::test]
async fn a_black_slate_is_skipped_for_the_first_coloured_frame() {
    // v0.7.0's own case (`test_black_slate_clip_yields_coloured_thumbnail`): 6 s of black, then red.
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let clip = make(
        "slate.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:d=6:r=10",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=320x240:d=24:r=10",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-f",
            "mp4",
        ],
    );
    let spec = ThumbnailSpec {
        seek_s: 1.5,
        ..SPEC
    };
    let image = thumbnail(&runner, Arc::new(MemorySource(clip)), &spec, LIMITS)
        .await
        .unwrap()
        .unwrap();
    let path = dir.path().join("thumb.webp");
    std::fs::write(&path, &image).unwrap();
    let rgb = pinned(
        "ffmpeg",
        &[
            "-v",
            "quiet",
            "-i",
            path.to_str().unwrap(),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
    );
    let pixels = rgb.len() / 3;
    let red: u64 = rgb.chunks_exact(3).map(|p| u64::from(p[0])).sum();
    let green: u64 = rgb.chunks_exact(3).map(|p| u64::from(p[1])).sum();
    assert!(pixels > 0 && red / pixels as u64 > 150, "not the red frame");
    assert!(green / (pixels as u64) < 60, "not the red frame");
}

#[tokio::test]
async fn the_probe_reports_what_ffprobe_reports() {
    // The playback tables of v0.7.0 were keyed on ffprobe's `format_name` and `codec_name`;
    // the engine's probe must name containers and codecs the same way.
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let a = ["-f", "lavfi", "-i", "sine=d=0.6:r=44100"];
    let cases: [(&str, Vec<&str>); 6] = [
        ("a.aiff", [&a[..], &["-c:a", "pcm_s16be"]].concat()),
        ("a.wma", [&a[..], &["-c:a", "wmav2"]].concat()),
        ("alac.m4a", [&a[..], &["-c:a", "alac"]].concat()),
        ("a.ac3", [&a[..], &["-c:a", "ac3"]].concat()),
        (
            "v.flv",
            [
                &["-f", "lavfi", "-i", "testsrc=s=64x48:r=10:d=0.6"][..],
                &a[..],
                &["-c:v", "libx264", "-c:a", "aac"],
            ]
            .concat(),
        ),
        (
            "v.3gp",
            [
                &["-f", "lavfi", "-i", "testsrc=s=64x48:r=10:d=0.6"][..],
                &a[..],
                &["-c:v", "libx264", "-c:a", "aac"],
            ]
            .concat(),
        ),
    ];
    for (name, args) in cases {
        let bytes = make(name, &args);
        let path = dir.path().join(name);
        std::fs::write(&path, &bytes).unwrap();
        let json: serde_json::Value = serde_json::from_slice(&pinned(
            "ffprobe",
            &[
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                path.to_str().unwrap(),
            ],
        ))
        .unwrap();
        let info = probe(&runner, Arc::new(MemorySource(bytes)), LIMITS)
            .await
            .unwrap();
        assert_eq!(
            info.format_name,
            json["format"]["format_name"].as_str().unwrap(),
            "{name}"
        );
        let streams = json["streams"].as_array().unwrap();
        assert_eq!(info.streams.len(), streams.len(), "{name}");
        for (ours, theirs) in info.streams.iter().zip(streams) {
            assert_eq!(ours.codec, theirs["codec_name"].as_str().unwrap(), "{name}");
        }
        assert_eq!(
            info.major_brand.as_deref(),
            json["format"]["tags"]["major_brand"].as_str(),
            "{name}"
        );
    }
}

#[tokio::test]
async fn a_rendition_carries_the_track_asked_for() {
    // v0.7.0's `test_playback_rendition_carries_the_chosen_track`: the track is told apart here
    // by its length (3 s first, 2 s second).
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let mkv = make(
        "two.mkv",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=3",
            "-f",
            "lavfi",
            "-i",
            "sine=f=880:d=2",
            "-map",
            "0:a",
            "-map",
            "1:a",
            "-c:a",
            "aac",
            "-f",
            "matroska",
        ],
    );
    for (track, seconds) in [(0, 3.0), (1, 2.0)] {
        let spec = RenditionSpec {
            audio_stream: track,
            bitrate_kbps: 128,
            downmix_to_stereo: false,
            resample_to_48k: false,
            max_bytes: 16 << 20,
        };
        let out = render(&runner, Arc::new(MemorySource(mkv.clone())), &spec, LIMITS)
            .await
            .unwrap();
        let info = probe(
            &runner,
            Arc::new(MemorySource(std::fs::read(&out).unwrap())),
            LIMITS,
        )
        .await
        .unwrap();
        let got = info.duration_s.unwrap();
        assert!((got - seconds).abs() < 0.1, "track {track}: {got} s");
    }
}

/// A 5 s mono ramp (`t / 10`, so the sample at second `t` is `t / 10`) in FLAC: a sample's value
/// says where in the recording it came from.
fn ramp() -> Vec<u8> {
    make(
        "ramp.flac",
        &[
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=t/10:s=16000:d=5",
            "-c:a",
            "flac",
        ],
    )
}

#[tokio::test]
async fn a_span_decode_returns_only_that_stretch_of_the_recording() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let span = SpanSpec {
        audio_stream: 0,
        start_s: 2.0,
        duration_s: 1.0,
    };
    let pcm = decode_span(&runner, Arc::new(MemorySource(ramp())), &span, LIMITS)
        .await
        .unwrap();
    assert!(
        (15_990..=16_010).contains(&pcm.len()),
        "one second of 16 kHz samples, got {}",
        pcm.len()
    );
    assert!(
        (pcm[0] - 0.2).abs() < 0.002,
        "starts at second 2: {}",
        pcm[0]
    );
    let last = pcm[pcm.len() - 1];
    assert!((last - 0.3).abs() < 0.002, "ends at second 3: {last}");
}

#[tokio::test]
async fn a_span_that_runs_past_the_end_is_cut_there_and_one_that_starts_past_it_is_empty() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let tail = SpanSpec {
        audio_stream: 0,
        start_s: 4.5,
        duration_s: 10.0,
    };
    let pcm = decode_span(&runner, Arc::new(MemorySource(ramp())), &tail, LIMITS)
        .await
        .unwrap();
    assert!(
        (7_990..=8_010).contains(&pcm.len()),
        "half a second, got {}",
        pcm.len()
    );
    let beyond = SpanSpec {
        start_s: 9.0,
        ..tail
    };
    let error = decode_span(&runner, Arc::new(MemorySource(ramp())), &beyond, LIMITS)
        .await
        .unwrap_err();
    assert!(matches!(error, DecodeError::ZeroDuration), "{error:?}");
}
