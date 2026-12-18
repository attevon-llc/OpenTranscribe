//! The probe through the sandboxed ffmpeg child: what it reports against ffprobe, and broken input.

mod common;

use std::sync::Arc;

use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::args::RenditionSpec;
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media::{probe, render};

use common::{LIMITS, MemorySource, Recorder, info_of, make, pinned};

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
            // The playback decision builds RFC 6381 codec strings from these.
            assert_eq!(
                ours.profile.as_deref(),
                theirs["profile"].as_str(),
                "{name}"
            );
            let level = theirs["level"].as_i64().and_then(|l| u32::try_from(l).ok());
            assert_eq!(ours.level, level, "{name}");
            assert_eq!(
                ours.pix_fmt.as_deref(),
                theirs["pix_fmt"].as_str(),
                "{name}"
            );
        }
        assert_eq!(
            info.major_brand(),
            json["format"]["tags"]["major_brand"].as_str(),
            "{name}"
        );
    }
}

#[tokio::test]
async fn the_probe_reports_dimensions_rates_tags_and_track_languages() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let video = make(
        "v.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=640x360:d=2:r=25",
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=2:r=44100",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-metadata",
            "title=Weekly sync",
            "-metadata",
            "creation_time=2023-12-25T14:30:45Z",
            "-metadata:s:a:0",
            "language=por",
            "-f",
            "mp4",
        ],
    );
    let info = info_of(&runner, video).await;
    assert_eq!(
        info.tags.get("title").map(String::as_str),
        Some("Weekly sync")
    );
    assert!(
        info.tags["creation_time"].starts_with("2023-12-25T14:30:45"),
        "{:?}",
        info.tags
    );
    assert!(info.format_long_name.is_some() && info.bit_rate.is_some());
    let video = info
        .streams
        .iter()
        .find(|s| s.kind == StreamKind::Video)
        .unwrap();
    assert_eq!((video.width, video.height), (Some(640), Some(360)));
    assert_eq!(video.profile.as_deref(), Some("High"));
    assert!(video.level.is_some_and(|l| l > 0), "{:?}", video.level);
    assert_eq!(video.pix_fmt.as_deref(), Some("yuv420p"));
    assert_eq!(video.frame_rate, Some(25.0));
    assert_eq!(video.frame_count, Some(50));
    let audio = info.audio(0).unwrap();
    assert_eq!((audio.channels, audio.sample_rate), (Some(1), Some(44_100)));
    assert_eq!(audio.profile.as_deref(), Some("LC"));
    assert_eq!(audio.tags.get("language").map(String::as_str), Some("por"));
    assert!(audio.index > video.index);
}

#[tokio::test]
async fn cover_art_is_reported_as_an_attached_picture() {
    // An MP3's cover is a video stream to ffprobe; the playback route must judge the file as
    // the audio it is, so the probe says which video stream is only a picture.
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let mp3 = make(
        "cover.mp3",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=d=0.6:r=44100",
            "-f",
            "lavfi",
            "-i",
            "color=s=16x16:d=0.1",
            "-map",
            "0",
            "-map",
            "1",
            "-c:a",
            "libmp3lame",
            "-c:v",
            "png",
            "-frames:v",
            "1",
            "-disposition:v",
            "attached_pic",
            "-f",
            "mp3",
        ],
    );
    let info = info_of(&runner, mp3).await;
    let cover = info
        .streams
        .iter()
        .find(|s| s.kind == StreamKind::Video)
        .unwrap();
    assert!(cover.is_attached_picture, "{cover:?}");
    assert!(!info.audio(0).unwrap().is_attached_picture);
}

#[tokio::test]
async fn a_file_that_is_no_media_is_corrupt_for_the_probe_too() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let result = probe(
        &runner,
        Arc::new(MemorySource(b"this is not a media file at all".repeat(40))),
        LIMITS,
    )
    .await;
    assert!(matches!(result, Err(DecodeError::Corrupt)), "{result:?}");
}

#[tokio::test]
async fn a_pipe_that_hides_the_length_is_probed_again_over_a_copy() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let mp3 = make(
        "a.mp3",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=d=3:r=44100",
            "-c:a",
            "libmp3lame",
            "-write_xing",
            "0",
        ],
    );
    let wav_file = make(
        "a.wav",
        &["-f", "lavfi", "-i", "sine=d=2:r=16000", "-c:a", "pcm_s16le"],
    );
    for (name, bytes, seconds) in [("mp3", mp3, 3.0), ("wav", wav_file, 2.0)] {
        let info = info_of(&runner, bytes).await;
        let got = info.duration_s.unwrap_or_default();
        assert!((got - seconds).abs() < 0.2, "{name}: {got} s");
    }
}
