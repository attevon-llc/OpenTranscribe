//! The diarization-only job over `JobsService.Submit`.

#![expect(
    clippy::expect_used,
    clippy::panic,
    reason = "helpers outside #[test] functions; a failed expect is a failed test"
)]

use std::sync::Arc;

use ot_engine_proto::v1 as pb;

use crate::common::{Bearer, SECRET, events, new_id};
use crate::harness::{CountingGender, DiarEngine, Options, start};

fn job(path: &str) -> pb::SubmitRequest {
    pb::SubmitRequest {
        job_id: new_id(),
        file_ref: "0b9a3b44-1b8e-4d0f-a3c4-7a3e9b2f1c55".into(),
        source: Some(pb::Source {
            location: Some(pb::source::Location::ScratchPath(path.into())),
        }),
        priority: pb::Priority::Bulk.into(),
        declared_duration_s: Some(30.0),
        asr: Some(pb::AsrOptions {
            family: pb::AsrFamily::External.into(),
            ..Default::default()
        }),
        diarization: Some(pb::DiarizationOptions {
            enabled: true,
            return_centroids: true,
            detect_overlap: true,
            ..Default::default()
        }),
        required_features: vec!["jobs.diarize".into()],
        ..Default::default()
    }
}

async fn result_of(e: &DiarEngine, req: pb::SubmitRequest) -> Vec<pb::job_event::Kind> {
    let mut c = pb::jobs_service_client::JobsServiceClient::with_interceptor(
        e.channel().await,
        Bearer(SECRET),
    );
    events(c.submit(req).await.expect("submit").into_inner()).await
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn request_gender_returns_a_verdict_per_speaker_and_only_when_asked() {
    let model = Arc::new(CountingGender::default());
    let e = start(Options {
        gender: Some(model.clone()),
        ..Options::default()
    })
    .await;
    let mut asked = job("/audio/30s.wav");
    asked
        .diarization
        .as_mut()
        .expect("diarization options")
        .request_gender = true;
    asked.required_features.push("jobs.gender".into());
    let ev = result_of(&e, asked).await;
    let Some(pb::job_event::Kind::Result(r)) = ev.last() else {
        panic!("no result: {ev:?}");
    };
    assert_eq!(r.speaker_gender.len(), 2, "{r:?}");
    assert_eq!(r.speaker_gender["SPEAKER_00"].label, "male");
    assert_eq!(model.calls(), 2);

    let ev = result_of(&e, job("/audio/30s.wav")).await;
    let Some(pb::job_event::Kind::Result(r)) = ev.last() else {
        panic!("no result: {ev:?}");
    };
    assert!(r.speaker_gender.is_empty());
    assert_eq!(model.calls(), 2, "not asked, not run");
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_diarization_job_returns_records_centroids_overlap_and_provenance() {
    let e = start(Options::default()).await;
    let ev = result_of(&e, job("/audio/30s.wav")).await;
    assert!(
        matches!(ev.first(), Some(pb::job_event::Kind::Accepted(_))),
        "{ev:?}"
    );
    let Some(pb::job_event::Kind::Result(r)) = ev.last() else {
        panic!("no result: {ev:?}");
    };
    assert_eq!(r.diarize_records.len(), 2);
    assert_eq!(r.diarize_records[0].speaker, "SPEAKER_00");
    assert_eq!(r.centroids.len(), 2);
    assert_eq!(r.centroids[0].vector.len(), 256);
    assert!(r.centroids_normalised);
    assert!(r.overlap.is_some());
    assert!((r.audio_duration_s - 30.0).abs() < 1e-9);
    let p = r.provenance.as_ref().expect("provenance");
    assert_eq!(p.diarization_provider, "ot-engine/speakrs");
    let t = r.stage_timings.as_ref().expect("timings");
    assert!(t.seconds.contains_key("diarization"), "{t:?}");
    assert!(t.transfer.as_ref().expect("transfer").upstream_h2d_bytes > 0);
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn centroids_and_overlap_are_only_returned_when_asked_for() {
    let e = start(Options::default()).await;
    let mut req = job("/audio/30s.wav");
    req.diarization = Some(pb::DiarizationOptions {
        enabled: true,
        ..Default::default()
    });
    let ev = result_of(&e, req).await;
    let Some(pb::job_event::Kind::Result(r)) = ev.last() else {
        panic!("no result: {ev:?}");
    };
    assert!(r.centroids.is_empty());
    assert!(r.overlap.is_none());
    e.stop().await;
}

async fn refused(e: &DiarEngine, req: pb::SubmitRequest) -> pb::JobError {
    let ev = result_of(e, req).await;
    match ev.last() {
        Some(pb::job_event::Kind::Error(err)) => err.clone(),
        other => panic!("expected an error, got {other:?} in {ev:?}"),
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn what_this_engine_does_not_serve_is_a_failed_precondition() {
    let e = start(Options::default()).await;
    let mut asr = job("/audio/30s.wav");
    asr.asr = Some(pb::AsrOptions {
        family: pb::AsrFamily::Parakeet.into(),
        ..Default::default()
    });
    assert_eq!(
        refused(&e, asr).await.code(),
        pb::ErrorCode::FailedPrecondition
    );

    let mut transcript = job("/audio/30s.wav");
    transcript.external_transcript = Some(pb::ExternalTranscript {
        language: "en".into(),
        segments: vec![pb::Segment::default()],
    });
    assert_eq!(
        refused(&e, transcript).await.code(),
        pb::ErrorCode::FailedPrecondition
    );

    let mut assigned = job("/audio/30s.wav");
    assigned.assembly = Some(pb::AssemblyOptions {
        mode: pb::AssemblyMode::Assigned.into(),
        ..Default::default()
    });
    assert_eq!(
        refused(&e, assigned).await.code(),
        pb::ErrorCode::FailedPrecondition
    );

    let mut waveform = job("/audio/30s.wav");
    waveform.return_waveform = true;
    assert_eq!(
        refused(&e, waveform).await.code(),
        pb::ErrorCode::FailedPrecondition
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_bad_request_is_invalid_and_undecodable_media_is_invalid() {
    let e = start(Options::default()).await;
    let mut off = job("/audio/30s.wav");
    off.diarization = Some(pb::DiarizationOptions::default());
    assert_eq!(
        refused(&e, off).await.code(),
        pb::ErrorCode::InvalidArgument
    );
    let mut unspecified = job("/audio/30s.wav");
    unspecified.asr = Some(pb::AsrOptions::default());
    assert_eq!(
        refused(&e, unspecified).await.code(),
        pb::ErrorCode::InvalidArgument
    );
    assert_eq!(
        refused(&e, job("/audio/bad")).await.code(),
        pb::ErrorCode::InvalidArgument
    );
    e.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn capacity_lists_what_the_wiring_serves() {
    let e = start(Options::default()).await;
    let mut a = pb::admin_service_client::AdminServiceClient::with_interceptor(
        e.channel().await,
        Bearer(SECRET),
    );
    let reply = a
        .capacity(pb::CapacityRequest {})
        .await
        .expect("capacity")
        .into_inner();
    for f in ["jobs.diarize", "embed.windows", "embed.quality"] {
        assert!(
            reply.features.iter().any(|x| x == f),
            "{f} in {:?}",
            reply.features
        );
    }
    assert!(
        reply
            .loaded_models
            .iter()
            .any(|m| m == "speakrs-community1")
    );
    e.stop().await;
}
