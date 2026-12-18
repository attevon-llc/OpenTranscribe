//! The playback rendition through the sandboxed ffmpeg child: audio-only AAC of the asked track.

mod common;

use std::sync::Arc;

use ot_engine_audio::ffmpeg::args::RenditionSpec;
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media::{probe, render};

use common::{LIMITS, MemorySource, Recorder, make};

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
    assert_eq!(rendered.major_brand(), Some("M4A "));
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
