//! The real ingest (L1-D's fetch and decode) behind the diarization wiring, on the scripted
//! backend: a canonical WAV under the scratch root goes through the WAV handoff into an f32
//! spool, which the runner reads as mapped host PCM.

#![expect(
    clippy::expect_used,
    reason = "helpers outside #[test] functions; a failed expect is a failed test"
)]

use ot_engine_proto::v1 as pb;
use tonic::Code;

use crate::common::{Bearer, SECRET, events, new_id};
use crate::harness::{DiarEngine, Options, start};

/// An ID3 header and then text: a name that promises audio over bytes that are none.
const NOT_AUDIO_MP3: &[u8] = b"ID3\x03\0\0\0\0\0\0not really audio";

/// A canonical WAV: 16 kHz, mono, s16, `seconds` of a quiet tone.
fn wav(seconds: usize) -> Vec<u8> {
    let samples = seconds * 16_000;
    let data_len = u32::try_from(samples * 2).expect("size");
    let mut out = Vec::new();
    out.extend_from_slice(b"RIFF");
    out.extend_from_slice(&(36 + data_len).to_le_bytes());
    out.extend_from_slice(b"WAVEfmt ");
    out.extend_from_slice(&16_u32.to_le_bytes());
    out.extend_from_slice(&1_u16.to_le_bytes());
    out.extend_from_slice(&1_u16.to_le_bytes());
    out.extend_from_slice(&16_000_u32.to_le_bytes());
    out.extend_from_slice(&32_000_u32.to_le_bytes());
    out.extend_from_slice(&2_u16.to_le_bytes());
    out.extend_from_slice(&16_u16.to_le_bytes());
    out.extend_from_slice(b"data");
    out.extend_from_slice(&data_len.to_le_bytes());
    for i in 0..samples {
        let v = ((i as f32 * 0.05).sin() * 3000.0) as i16;
        out.extend_from_slice(&v.to_le_bytes());
    }
    out
}

async fn engine(dir: &tempfile::TempDir) -> DiarEngine {
    std::fs::write(dir.path().join("talk.wav"), wav(4)).expect("wav");
    std::fs::write(dir.path().join("talk.mp3"), NOT_AUDIO_MP3).expect("mp3");
    start(Options {
        scratch: Some(dir.path().to_path_buf()),
        ..Options::default()
    })
    .await
}

fn path(dir: &tempfile::TempDir, name: &str) -> String {
    dir.path().join(name).display().to_string()
}

async fn embed_status(e: &DiarEngine, name_path: String) -> tonic::Status {
    let mut embed = pb::embed_service_client::EmbedServiceClient::with_interceptor(
        e.channel().await,
        Bearer(SECRET),
    );
    embed
        .embed(pb::EmbedRequest {
            input: Some(pb::embed_request::Input::Source(pb::Source {
                location: Some(pb::source::Location::ScratchPath(name_path)),
            })),
            items: vec![pb::EmbedItem {
                item_id: "a".into(),
                windows: vec![pb::TimeSpan {
                    start_s: 0.0,
                    end_s: 1.0,
                }],
            }],
            priority: pb::Priority::Bulk.into(),
            ..Default::default()
        })
        .await
        .expect_err("the source cannot be read")
}

/// A decoder child that cannot run is the engine's fault, not the file's: the request is refused
/// as unsupported, never judged a bad file. The condition is made here, by configuring an
/// ffmpeg that does not exist, so the result does not depend on what the host's ffmpeg lacks.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn what_needs_the_child_gets_the_typed_refusal_when_the_child_cannot_run() {
    let dir = tempfile::tempdir().expect("tempdir");
    std::fs::write(dir.path().join("talk.mp3"), NOT_AUDIO_MP3).expect("mp3");
    let e = start(Options {
        scratch: Some(dir.path().to_path_buf()),
        ffmpeg: Some(dir.path().join("no-such-ffmpeg")),
        ..Options::default()
    })
    .await;
    let status = embed_status(&e, path(&dir, "talk.mp3")).await;
    assert_eq!(status.code(), Code::FailedPrecondition, "{status:?}");
    e.stop().await;
}

/// With a working child the same bytes are a bad file: the caller's error, with the file's own
/// message and no refusal.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_file_that_is_not_audio_is_the_callers_error_when_the_child_runs() {
    let dir = tempfile::tempdir().expect("tempdir");
    let e = engine(&dir).await;
    let status = embed_status(&e, path(&dir, "talk.mp3")).await;
    assert_eq!(status.code(), Code::InvalidArgument, "{status:?}");
    let missing = embed_status(&e, path(&dir, "absent.wav")).await;
    assert_eq!(missing.code(), Code::InvalidArgument, "{missing:?}");
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_job_and_an_embed_request_read_the_same_recording_and_a_waveform_comes_back() {
    let dir = tempfile::tempdir().expect("tempdir");
    let e = engine(&dir).await;
    let source = pb::Source {
        location: Some(pb::source::Location::ScratchPath(path(&dir, "talk.wav"))),
    };
    let mut jobs = pb::jobs_service_client::JobsServiceClient::with_interceptor(
        e.channel().await,
        Bearer(SECRET),
    );
    let req = pb::SubmitRequest {
        job_id: new_id(),
        file_ref: "0b9a3b44-1b8e-4d0f-a3c4-7a3e9b2f1c55".into(),
        source: Some(source.clone()),
        priority: pb::Priority::Bulk.into(),
        asr: Some(pb::AsrOptions {
            family: pb::AsrFamily::External.into(),
            ..Default::default()
        }),
        diarization: Some(pb::DiarizationOptions {
            enabled: true,
            ..Default::default()
        }),
        return_waveform: true,
        required_features: vec!["jobs.diarize".into(), "result.waveform".into()],
        ..Default::default()
    };
    let ev = events(jobs.submit(req).await.expect("submit").into_inner()).await;
    // The three waveforms exceed the test's 4 KiB chunk size, so the result arrives in chunks.
    let bytes: Vec<u8> = ev
        .iter()
        .filter_map(|e| match e {
            pb::job_event::Kind::ResultChunk(c) => Some(c.data.clone()),
            _ => None,
        })
        .flatten()
        .collect();
    let r = prost::Message::decode(bytes.as_slice())
        .map(|r: pb::JobResult| r)
        .expect("result");
    assert!((r.audio_duration_s - 4.0).abs() < 1e-6);
    for name in ["small", "medium", "large"] {
        let w = r
            .waveform
            .get(name)
            .unwrap_or_else(|| panic!("{name} missing"));
        assert_eq!(w.samples as usize, w.data.len());
        assert_eq!(w.sample_rate, 22_050);
    }
    let mut embed = pb::embed_service_client::EmbedServiceClient::with_interceptor(
        e.channel().await,
        Bearer(SECRET),
    );
    let reply = embed
        .embed(pb::EmbedRequest {
            input: Some(pb::embed_request::Input::Source(source)),
            items: vec![pb::EmbedItem {
                item_id: "a".into(),
                windows: vec![pb::TimeSpan {
                    start_s: 0.5,
                    end_s: 3.5,
                }],
            }],
            priority: pb::Priority::Bulk.into(),
            ..Default::default()
        })
        .await
        .expect("embed")
        .into_inner();
    assert_eq!(reply.vectors[0].windows_used, 1);
    // A source outside the scratch root is refused the same way for every entry point.
    let escape = embed
        .embed(pb::EmbedRequest {
            input: Some(pb::embed_request::Input::Source(pb::Source {
                location: Some(pb::source::Location::ScratchPath("/etc/passwd".into())),
            })),
            items: vec![pb::EmbedItem {
                item_id: "a".into(),
                windows: vec![pb::TimeSpan {
                    start_s: 0.0,
                    end_s: 1.0,
                }],
            }],
            priority: pb::Priority::Bulk.into(),
            ..Default::default()
        })
        .await
        .expect_err("outside scratch");
    assert_eq!(escape.code(), Code::InvalidArgument);
    e.stop().await;
}
