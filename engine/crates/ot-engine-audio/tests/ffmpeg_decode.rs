//! The audio decoder on the sandboxed ffmpeg child, over a fixture matrix the pinned ffmpeg makes:
//! the broken inputs `v0.6.1:backend/tests/integration/test_preprocess_broken_inputs.py` covers (corrupt,
//! video without audio, zero length), a `moov`-at-end MP4, an MKV with two audio tracks, a missing
//! track, cancellation, and the decoders the child opened.

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]

mod common;

use std::sync::Arc;
use std::time::{Duration, Instant};

use ot_engine_audio::decoder::{CodecKind, ContainerKind, Decoder};
use ot_engine_audio::errors::{DecodeError, text};
use ot_engine_audio::ffmpeg::verify::{PINNED_VERSION, VerifyError, verify};

use common::{MemorySource, Recorder, decoder, drain, make, request, tone};

fn args(owned: &[String], rest: &[&str]) -> Vec<String> {
    owned
        .iter()
        .cloned()
        .chain(rest.iter().map(|s| (*s).to_owned()))
        .collect()
}

fn refs(v: &[String]) -> Vec<&str> {
    v.iter().map(String::as_str).collect()
}

/// A two-second video with AAC audio, `moov` at the end (no faststart: the phone-camera case).
fn moov_at_end_mp4() -> Vec<u8> {
    let a = args(
        &[
            "-f".into(),
            "lavfi".into(),
            "-i".into(),
            "testsrc=s=160x120:d=2:r=10".into(),
        ],
        &[],
    );
    let a = args(&a, &refs(&tone(2)));
    let a = args(&a, &["-c:v", "libx264", "-c:a", "aac", "-f", "mp4"]);
    let bytes = make("moov_end.mp4", &refs(&a));
    let moov = bytes.windows(4).position(|w| w == b"moov").unwrap();
    let mdat = bytes.windows(4).position(|w| w == b"mdat").unwrap();
    assert!(moov > mdat, "the fixture must have moov after mdat");
    bytes
}

async fn decode(bytes: Vec<u8>, track: u32) -> (Vec<i16>, Result<(), DecodeError>, Arc<Recorder>) {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let decoder = decoder(dir.path(), &recorder);
    let mut session = match decoder.start(request(track), Arc::new(MemorySource(bytes))) {
        Ok(s) => s,
        Err(e) => return (Vec::new(), Err(e), recorder),
    };
    let (blocks, error) = drain(&mut session).await;
    let samples = blocks
        .iter()
        .flat_map(|b| b.samples.iter().copied())
        .collect();
    (samples, error.map_or(Ok(()), Err), recorder)
}

#[tokio::test]
async fn the_ffmpeg_under_test_is_the_pinned_build() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let verified = verify(&runner).await.unwrap();
    assert_eq!(verified.version, PINNED_VERSION);
}

#[tokio::test]
async fn another_ffmpeg_is_refused() {
    let host = std::path::Path::new("/usr/bin/ffmpeg");
    if !host.exists() {
        return; // only a host with a distro ffmpeg has a wrong binary to offer
    }
    let dir = tempfile::tempdir().unwrap();
    let mut settings = common::settings(dir.path());
    settings.ffmpeg = host.to_owned();
    let runner = ot_engine_audio::ffmpeg::runner::Runner::new(settings);
    // The distro build is refused either way: by version, or because it cannot even start in
    // the sandbox (Ubuntu's links OpenBLAS, which starts a thread per core under RLIMIT_AS).
    let err = verify(&runner).await.unwrap_err();
    assert!(
        matches!(
            err,
            VerifyError::WrongVersion { .. } | VerifyError::NotRunnable(_)
        ),
        "{err:?}"
    );
}

#[tokio::test]
async fn a_moov_at_end_mp4_decodes_from_a_seekable_copy_and_opens_only_the_audio_decoder() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let decoder = decoder(dir.path(), &recorder);
    let mut session = decoder
        .start(request(0), Arc::new(MemorySource(moov_at_end_mp4())))
        .unwrap();
    let probe = (&mut session.probe).await.unwrap().unwrap();
    assert_eq!(probe.container, ContainerKind::Mp4);
    assert_eq!(probe.audio_streams, 1);
    assert_eq!(
        probe.opened_decoders,
        vec![CodecKind::Aac],
        "no video decoder"
    );
    let (blocks, error) = drain(&mut session).await;
    assert!(error.is_none(), "{error:?}");
    let samples: usize = blocks.iter().map(|b| b.samples.len()).sum();
    assert!((31_000..=33_000).contains(&samples), "{samples}");
    assert!(blocks.iter().enumerate().all(|(i, b)| b.index == i as u64));
    // the spool copy is gone with the run
    let left = std::fs::read_dir(dir.path().join("input")).unwrap().count();
    assert_eq!(left, 0);
}

#[tokio::test]
async fn an_mkv_with_two_audio_tracks_decodes_the_one_asked_for() {
    let a = args(&tone(3), &["-f", "lavfi", "-i", "sine=f=880:d=2:r=48000"]);
    let a = args(
        &a,
        &[
            "-map",
            "0:a",
            "-map",
            "1:a",
            "-c:a:0",
            "aac",
            "-c:a:1",
            "libmp3lame",
            "-f",
            "matroska",
        ],
    );
    let mkv = make("two.mkv", &refs(&a));
    let (first, ok, _) = decode(mkv.clone(), 0).await;
    ok.unwrap();
    let (second, ok, _) = decode(mkv.clone(), 1).await;
    ok.unwrap();
    assert!((47_000..=49_000).contains(&first.len()), "{}", first.len());
    assert!(
        (31_000..=33_000).contains(&second.len()),
        "{}",
        second.len()
    );
    let (_, missing, _) = decode(mkv, 2).await;
    let err = missing.unwrap_err();
    assert!(
        matches!(err, DecodeError::TrackOutOfRange { requested: 2 }),
        "{err:?}"
    );
}

#[tokio::test]
async fn a_video_without_audio_is_no_audio_stream() {
    let video = make(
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
    let (_, result, _) = decode(video, 0).await;
    let err = result.unwrap_err();
    assert!(matches!(err, DecodeError::NoAudioStream), "{err:?}");
    assert_eq!(err.user_message(), text::NO_AUDIO);
}

#[tokio::test]
async fn a_corrupt_container_and_an_empty_file_get_their_own_sentences() {
    let noise: Vec<u8> = (0..512u32)
        .map(|i| (i.wrapping_mul(2_654_435_761) >> 24) as u8)
        .collect();
    let (_, corrupt, _) = decode(noise, 0).await;
    let corrupt = corrupt.unwrap_err();
    assert!(matches!(corrupt, DecodeError::Corrupt), "{corrupt:?}");
    let (_, empty, _) = decode(Vec::new(), 0).await;
    let empty = empty.unwrap_err();
    assert!(matches!(empty, DecodeError::EmptyInput), "{empty:?}");
    let messages = [
        corrupt.user_message(),
        empty.user_message(),
        text::NO_AUDIO.to_owned(),
    ];
    for m in &messages {
        assert!(
            !m.contains("/tmp") && !m.to_lowercase().contains("ffmpeg"),
            "{m}"
        );
    }
    assert_ne!(messages[0], messages[1]);
    assert_ne!(messages[0], messages[2]);
}

#[tokio::test]
async fn common_audio_containers_stream_through_the_pipe() {
    for (name, codec, container) in [
        ("a.wav", "pcm_s16le", ContainerKind::Wav),
        ("a.flac", "flac", ContainerKind::Flac),
        ("a.mp3", "libmp3lame", ContainerKind::Mp3),
        ("a.ogg", "flac", ContainerKind::Ogg),
        ("a.m4a", "aac", ContainerKind::Mp4),
    ] {
        let a = args(&tone(2), &["-c:a", codec]);
        let bytes = make(name, &refs(&a));
        let dir = tempfile::tempdir().unwrap();
        let recorder = Arc::new(Recorder::default());
        let decoder = decoder(dir.path(), &recorder);
        let mut session = decoder
            .start(request(0), Arc::new(MemorySource(bytes)))
            .unwrap();
        let probe = (&mut session.probe).await.unwrap().unwrap();
        assert_eq!(probe.container, container, "{name}");
        assert_eq!(probe.opened_decoders.len(), 1, "{name}");
        let (blocks, error) = drain(&mut session).await;
        assert!(error.is_none(), "{name}: {error:?}");
        let samples: usize = blocks.iter().map(|b| b.samples.len()).sum();
        assert!((31_000..=34_000).contains(&samples), "{name}: {samples}");
    }
}

#[tokio::test]
async fn dropping_the_session_ends_and_reaps_the_child() {
    let a = args(&tone(600), &["-c:a", "flac"]);
    let bytes = make("long.flac", &refs(&a));
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let decoder = decoder(dir.path(), &recorder);
    let mut session = decoder
        .start(request(0), Arc::new(MemorySource(bytes)))
        .unwrap();
    let first = session.blocks.recv().await.unwrap();
    assert!(first.is_ok());
    drop(session);
    let deadline = Instant::now() + Duration::from_secs(10);
    while recorder.reaped.lock().unwrap().is_empty() {
        assert!(Instant::now() < deadline, "the child was not reaped");
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    let reaped = recorder.reaped.lock().unwrap()[0];
    assert!(reaped.exit.is_some(), "{reaped:?}");
}
