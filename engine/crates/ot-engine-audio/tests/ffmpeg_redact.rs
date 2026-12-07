//! `MediaService.Redact` through the sandboxed ffmpeg child: what is silent, what is kept, what is
//! dropped.
//!
//! Measured with the pinned ffmpeg's `astats` and `-f md5` (test setup, outside the sandbox).

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]

mod common;

use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media::probe;
use ot_engine_audio::ffmpeg::redact::{RedactSpec, RedactStyle, redact};
use ot_engine_audio::ffmpeg::runner::Limits;

use common::{MemorySource, Recorder, make};

const LIMITS: Limits = Limits {
    cpu_seconds: 120,
    address_space_mib: 2048,
    wall_clock: Duration::from_secs(120),
    nice: 0,
};

fn spec(style: RedactStyle, copy_video: bool, audio_stream: u32) -> RedactSpec {
    RedactSpec {
        audio_stream,
        style,
        fade_ms: 10,
        intervals: vec![(3.0, 4.0), (8.0, 8.5)],
        bitrate_kbps: 128,
        downmix_to_stereo: false,
        resample_to_48k: false,
        copy_video,
        max_bytes: 64 << 20,
    }
}

/// A video with two audio tracks: 440 Hz and 880 Hz sines, 12 s.
fn two_track_video() -> Vec<u8> {
    make(
        "in.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=160x120:d=12:r=10",
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=12:r=44100",
            "-f",
            "lavfi",
            "-i",
            "sine=f=880:d=12:r=44100",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "2:a",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-f",
            "mp4",
        ],
    )
}

fn tool(name: &str, args: &[&str]) -> std::process::Output {
    let ffmpeg = common::ffmpeg();
    let prefix = ffmpeg.parent().unwrap().parent().unwrap();
    std::process::Command::new(prefix.join("bin").join(name))
        .args(args)
        .env("LD_LIBRARY_PATH", prefix.join("lib"))
        .output()
        .unwrap()
}

/// The overall RMS level in dB of `from..from+len` seconds of the first audio stream.
fn rms_db(file: &Path, from: f64, len: f64) -> f64 {
    let out = tool(
        "ffmpeg",
        &[
            "-hide_banner",
            "-nostats",
            "-ss",
            &from.to_string(),
            "-t",
            &len.to_string(),
            "-i",
            file.to_str().unwrap(),
            "-map",
            "0:a:0",
            "-af",
            "astats=measure_perchannel=none",
            "-f",
            "null",
            "-",
        ],
    );
    let log = String::from_utf8_lossy(&out.stderr);
    let line = log.lines().find(|l| l.contains("RMS level dB:"));
    assert!(line.is_some(), "no astats in {log}");
    line.unwrap()
        .rsplit(':')
        .next()
        .unwrap()
        .trim()
        .parse()
        .unwrap()
}

/// The MD5 of the first video stream's packets, without decoding them.
fn video_md5(file: &Path) -> String {
    let out = tool(
        "ffmpeg",
        &[
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            file.to_str().unwrap(),
            "-map",
            "0:v:0",
            "-c",
            "copy",
            "-f",
            "md5",
            "-",
        ],
    );
    String::from_utf8(out.stdout).unwrap().trim().to_owned()
}

#[tokio::test]
async fn a_video_keeps_its_picture_byte_for_byte_and_silences_the_intervals_of_one_track() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let original = two_track_video();
    let source = dir.path().join("original.mp4");
    std::fs::write(&source, &original).unwrap();

    let out = redact(
        &runner,
        Arc::new(MemorySource(original)),
        &spec(RedactStyle::Mute, true, 1),
        LIMITS,
    )
    .await
    .unwrap();
    let copy: &Path = out.as_ref();

    assert!(rms_db(copy, 3.05, 0.9) < -60.0, "inside the interval");
    assert!(
        rms_db(copy, 8.05, 0.4) < -60.0,
        "inside the second interval"
    );
    for (from, len) in [(0.5, 2.0), (4.2, 3.5), (9.0, 2.5)] {
        let level = rms_db(copy, from, len);
        assert!(
            (-27.0..-21.0).contains(&level),
            "outside the intervals ({from}): {level} dB"
        );
    }
    assert_eq!(
        video_md5(copy),
        video_md5(&source),
        "the picture is untouched"
    );

    let bytes = std::fs::read(copy).unwrap();
    let info = probe(&runner, Arc::new(MemorySource(bytes)), LIMITS)
        .await
        .unwrap();
    let audio = info
        .streams
        .iter()
        .filter(|s| s.kind == StreamKind::Audio)
        .count();
    let video = info
        .streams
        .iter()
        .filter(|s| s.kind == StreamKind::Video)
        .count();
    assert_eq!((video, audio), (1, 1), "the other audio track is dropped");
}

#[tokio::test]
async fn the_chosen_track_is_the_one_that_is_kept() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let out = redact(
        &runner,
        Arc::new(MemorySource(two_track_video())),
        &spec(RedactStyle::Mute, true, 1),
        LIMITS,
    )
    .await
    .unwrap();
    // The 880 Hz track keeps playing outside the intervals: zero crossings of the first second
    // tell it from the 440 Hz one (about 1760 against 880 per second).
    let pcm = tool(
        "ffmpeg",
        &[
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            "0.5",
            "-t",
            "1",
            "-i",
            out.to_str().unwrap(),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-f",
            "s16le",
            "-",
        ],
    )
    .stdout;
    let samples: Vec<i16> = pcm
        .chunks_exact(2)
        .map(|b| i16::from_le_bytes([b[0], b[1]]))
        .collect();
    let crossings = samples
        .windows(2)
        .filter(|w| (w[0] < 0) != (w[1] < 0))
        .count();
    assert!(
        (1700..1820).contains(&crossings),
        "{crossings} zero crossings"
    );
}

#[tokio::test]
async fn a_tone_replaces_the_audio_inside_the_intervals() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let out = redact(
        &runner,
        Arc::new(MemorySource(two_track_video())),
        &spec(RedactStyle::Tone, true, 0),
        LIMITS,
    )
    .await
    .unwrap();
    let inside = rms_db(&out, 3.05, 0.9);
    // A sine at -20 dBFS peak is -23 dB RMS.
    assert!((-26.0..-20.0).contains(&inside), "{inside} dB");
}

#[tokio::test]
async fn audio_alone_comes_back_as_an_m4a_without_a_picture() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let flac = make(
        "in.flac",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=12:r=44100",
            "-c:a",
            "flac",
        ],
    );
    let out = redact(
        &runner,
        Arc::new(MemorySource(flac)),
        &spec(RedactStyle::Mute, false, 0),
        LIMITS,
    )
    .await
    .unwrap();
    assert!(rms_db(&out, 3.05, 0.9) < -60.0);
    let info = probe(
        &runner,
        Arc::new(MemorySource(std::fs::read(&out).unwrap())),
        LIMITS,
    )
    .await
    .unwrap();
    assert_eq!(info.major_brand.as_deref(), Some("M4A "));
    assert!(info.streams.iter().all(|s| s.kind == StreamKind::Audio));
}

#[tokio::test]
async fn a_track_the_file_does_not_have_is_refused_with_the_decode_sentence() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let err = redact(
        &runner,
        Arc::new(MemorySource(two_track_video())),
        &spec(RedactStyle::Mute, true, 5),
        LIMITS,
    )
    .await
    .unwrap_err();
    assert!(
        matches!(err, DecodeError::TrackOutOfRange { requested: 5 }),
        "{err:?}"
    );
}
