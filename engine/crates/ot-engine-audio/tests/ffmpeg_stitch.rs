//! Stitching recorded parts through the sandboxed ffmpeg child: by copy, or re-encoded.

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]

mod common;

use std::sync::Arc;

use ot_engine_audio::ffmpeg::args::StitchSpec;
use ot_engine_audio::ffmpeg::media::{can_copy, stitch};

use common::{LIMITS, Recorder, info_of, make};

fn write_part(dir: &std::path::Path, name: &str, args: &[&str]) -> std::path::PathBuf {
    let path = dir.join(name);
    std::fs::write(&path, make(name, args)).unwrap();
    path
}

#[tokio::test]
async fn parts_that_share_codecs_are_joined_by_copy_in_order() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let args = [
        "-f",
        "lavfi",
        "-i",
        "testsrc=s=160x120:d=2:r=10",
        "-c:v",
        "libx264",
        "-f",
        "mp4",
    ];
    // A quote in a name must reach the concat list escaped, not end its line.
    let first = write_part(dir.path(), "it's part 1.mp4", &args);
    let second = write_part(dir.path(), "part 2.mp4", &args);
    let infos = [
        info_of(&runner, std::fs::read(&first).unwrap()).await,
        info_of(&runner, std::fs::read(&second).unwrap()).await,
    ];
    assert!(can_copy(&infos));
    let spec = StitchSpec::new("mp4", true, 1 << 30).unwrap();
    let out = stitch(&runner, &[first, second], &spec, LIMITS)
        .await
        .unwrap();
    assert!(out.to_string_lossy().ends_with(".mp4"));
    let joined = info_of(&runner, std::fs::read(&out).unwrap()).await;
    let got = joined.duration_s.unwrap();
    assert!((got - 4.0).abs() < 0.3, "{got} s");
    assert_eq!(joined.stitch_signature(), infos[0].stitch_signature());
}

#[tokio::test]
async fn parts_with_other_codecs_are_reencoded_to_one_stream() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let first = write_part(
        dir.path(),
        "a.m4a",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=2:r=44100",
            "-c:a",
            "aac",
            "-f",
            "ipod",
        ],
    );
    let second = write_part(
        dir.path(),
        "b.m4a",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=660:d=2:r=48000",
            "-c:a",
            "aac",
            "-f",
            "ipod",
        ],
    );
    let infos = [
        info_of(&runner, std::fs::read(&first).unwrap()).await,
        info_of(&runner, std::fs::read(&second).unwrap()).await,
    ];
    assert!(!can_copy(&infos), "44.1 and 48 kHz differ");
    let spec = StitchSpec::new("m4a", false, 1 << 30).unwrap();
    let out = stitch(&runner, &[first, second], &spec, LIMITS)
        .await
        .unwrap();
    let joined = info_of(&runner, std::fs::read(&out).unwrap()).await;
    let got = joined.duration_s.unwrap();
    assert!((got - 4.0).abs() < 0.5, "{got} s");
    assert_eq!(joined.audio(0).unwrap().codec, "aac");
}

#[tokio::test]
async fn a_part_path_with_a_line_break_is_never_listed() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let spec = StitchSpec::new("mp4", true, 1 << 30).unwrap();
    let hostile = std::path::PathBuf::from("/scratch/a\nfile '/etc/passwd'.mp4");
    let result = stitch(&runner, &[hostile], &spec, LIMITS).await;
    assert!(result.is_err(), "{result:?}");
    assert!(
        recorder.reaped.lock().unwrap().is_empty(),
        "no child was started"
    );
}
