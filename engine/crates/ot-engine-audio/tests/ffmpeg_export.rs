//! The WAV, the audio export and the subtitle mux through the sandboxed ffmpeg child.

mod common;

use std::sync::Arc;

use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::args::{SubtitleMuxSpec, SubtitleTarget};
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media::{
    ExportFormat, ExportRequest, audio_export, subtitle_mux, wav,
};

use common::{LIMITS, MemorySource, Recorder, info_of, make};

fn two_track_mkv() -> Vec<u8> {
    make(
        "two.mkv",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=3:r=44100",
            "-f",
            "lavfi",
            "-i",
            "sine=f=880:d=2:r=44100",
            "-map",
            "0:a",
            "-map",
            "1:a",
            "-c:a",
            "aac",
            "-f",
            "matroska",
        ],
    )
}

#[tokio::test]
async fn the_wav_is_the_asked_track_at_16k_mono_s16() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    for (track, seconds) in [(0, 3.0), (1, 2.0)] {
        let out = wav(
            &runner,
            Arc::new(MemorySource(two_track_mkv())),
            track,
            1 << 30,
            LIMITS,
        )
        .await
        .unwrap();
        let info = info_of(&runner, std::fs::read(&out).unwrap()).await;
        assert_eq!(info.format_name, "wav");
        let a = info.audio(0).unwrap();
        assert_eq!(
            (a.codec.as_str(), a.sample_rate, a.channels),
            ("pcm_s16le", Some(16_000), Some(1))
        );
        let got = info.duration_s.unwrap();
        assert!((got - seconds).abs() < 0.1, "track {track}: {got} s");
    }
}

#[tokio::test]
async fn the_wav_names_a_missing_track_as_the_decode_does() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let out_of_range = wav(
        &runner,
        Arc::new(MemorySource(two_track_mkv())),
        5,
        1 << 30,
        LIMITS,
    )
    .await;
    assert!(
        matches!(
            out_of_range,
            Err(DecodeError::TrackOutOfRange { requested: 5 })
        ),
        "{out_of_range:?}"
    );
    let silent = make(
        "silent.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=64x48:d=1:r=10",
            "-c:v",
            "libx264",
            "-f",
            "mp4",
        ],
    );
    let none = wav(&runner, Arc::new(MemorySource(silent)), 0, 1 << 30, LIMITS).await;
    assert!(matches!(none, Err(DecodeError::NoAudioStream)), "{none:?}");
}

fn av_mp4() -> Vec<u8> {
    make(
        "av.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=160x120:d=2:r=10",
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=2:r=44100",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-f",
            "mp4",
        ],
    )
}

fn silent_mp4() -> Vec<u8> {
    make(
        "silent.mp4",
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=64x48:d=1:r=10",
            "-c:v",
            "libx264",
            "-f",
            "mp4",
        ],
    )
}

#[tokio::test]
async fn an_audio_export_is_the_asked_format_and_names_its_own_file() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    for (format, extension, content_type, codec, container) in [
        (ExportFormat::Mp3, "mp3", "audio/mpeg", "mp3", "mp3"),
        (ExportFormat::Wav, "wav", "audio/wav", "pcm_s16le", "wav"),
        (ExportFormat::Flac, "flac", "audio/flac", "flac", "flac"),
        // The AAC track is copied into M4A, not re-encoded.
        (
            ExportFormat::Original,
            "m4a",
            "audio/mp4",
            "aac",
            "mov,mp4,m4a,3gp,3g2,mj2",
        ),
    ] {
        let export = audio_export(
            &runner,
            Arc::new(MemorySource(av_mp4())),
            ExportRequest {
                format,
                audio_stream: 0,
                max_bytes: 1 << 30,
            },
            LIMITS,
        )
        .await
        .unwrap();
        assert_eq!(
            (export.extension, export.content_type),
            (extension, content_type)
        );
        assert!(
            export
                .path
                .to_string_lossy()
                .ends_with(&format!(".{extension}"))
        );
        let info = info_of(&runner, std::fs::read(&export.path).unwrap()).await;
        assert_eq!(info.format_name, container, "{format:?}");
        assert_eq!(info.audio(0).unwrap().codec, codec, "{format:?}");
        assert!(info.streams.iter().all(|s| s.kind == StreamKind::Audio));
        let got = info.duration_s.unwrap();
        assert!((got - 2.0).abs() < 0.3, "{format:?}: {got} s");
    }
}

#[tokio::test]
async fn an_original_export_of_a_codec_without_a_container_becomes_mp3() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    let amr = make(
        "tone.mka",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=1:r=8000",
            "-c:a",
            "adpcm_ms",
            "-f",
            "matroska",
        ],
    );
    let export = audio_export(
        &runner,
        Arc::new(MemorySource(amr)),
        ExportRequest {
            format: ExportFormat::Original,
            audio_stream: 0,
            max_bytes: 1 << 30,
        },
        LIMITS,
    )
    .await
    .unwrap();
    assert_eq!(
        (export.extension, export.content_type),
        ("mp3", "audio/mpeg")
    );
}

#[tokio::test]
async fn an_audio_export_names_a_missing_track_as_the_decode_does() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    for format in [
        ExportFormat::Mp3,
        ExportFormat::Wav,
        ExportFormat::Flac,
        ExportFormat::Original,
    ] {
        let none = audio_export(
            &runner,
            Arc::new(MemorySource(silent_mp4())),
            ExportRequest {
                format,
                audio_stream: 0,
                max_bytes: 1 << 30,
            },
            LIMITS,
        )
        .await;
        assert!(
            matches!(none, Err(DecodeError::NoAudioStream)),
            "{format:?}: {none:?}"
        );
    }
    let out_of_range = audio_export(
        &runner,
        Arc::new(MemorySource(two_track_mkv())),
        ExportRequest {
            format: ExportFormat::Original,
            audio_stream: 5,
            max_bytes: 1 << 30,
        },
        LIMITS,
    )
    .await;
    assert!(
        matches!(
            out_of_range,
            Err(DecodeError::TrackOutOfRange { requested: 5 })
        ),
        "{out_of_range:?}"
    );
}

const SRT: &[u8] = b"1\n00:00:00,000 --> 00:00:01,000\nSpeaker 1: hello\n\n";

#[tokio::test]
async fn a_subtitle_mux_adds_a_default_english_track_and_copies_the_rest() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    for (target, suffix, codec) in [
        (SubtitleTarget::Mp4, ".mp4", "mov_text"),
        (SubtitleTarget::Mkv, ".mkv", "subrip"),
    ] {
        let spec = SubtitleMuxSpec {
            target,
            max_bytes: 1 << 30,
        };
        let out = subtitle_mux(
            &runner,
            Arc::new(MemorySource(av_mp4())),
            SRT,
            &spec,
            LIMITS,
        )
        .await
        .unwrap();
        assert!(out.to_string_lossy().ends_with(suffix));
        let info = info_of(&runner, std::fs::read(&out).unwrap()).await;
        let kinds: Vec<_> = info
            .streams
            .iter()
            .map(|s| (s.kind, s.codec.as_str()))
            .collect();
        assert!(kinds.contains(&(StreamKind::Video, "h264")), "{kinds:?}");
        assert!(kinds.contains(&(StreamKind::Audio, "aac")), "{kinds:?}");
        assert!(kinds.contains(&(StreamKind::Subtitle, codec)), "{kinds:?}");
        let track = info
            .streams
            .iter()
            .find(|s| s.kind == StreamKind::Subtitle)
            .unwrap();
        assert_eq!(track.tags.get("language").map(String::as_str), Some("eng"));
        assert!(track.is_default);
    }
}

#[tokio::test]
async fn an_audio_export_carries_the_track_asked_for() {
    let dir = tempfile::tempdir().unwrap();
    let recorder = Arc::new(Recorder::default());
    let runner = common::runner(dir.path(), &recorder);
    for (track, seconds) in [(0, 3.0), (1, 2.0)] {
        let export = audio_export(
            &runner,
            Arc::new(MemorySource(two_track_mkv())),
            ExportRequest {
                format: ExportFormat::Wav,
                audio_stream: track,
                max_bytes: 1 << 30,
            },
            LIMITS,
        )
        .await
        .unwrap();
        let info = info_of(&runner, std::fs::read(&export.path).unwrap()).await;
        let got = info.duration_s.unwrap();
        assert!((got - seconds).abs() < 0.1, "track {track}: {got} s");
    }
}
