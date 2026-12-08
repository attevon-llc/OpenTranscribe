//! `Jobs` and `Admin` over gRPC on loopback: reattach, replay, cancel, get, forget, chunked
//! results, feature gating, admission refusals with retry info, and capacity.

mod common;

use std::sync::atomic::Ordering;
use std::time::Duration;

use common::{admin, events, jobs, new_id, request, settings, start};
use ot_engine_proto::v1 as pb;
use pb::job_event::Kind;
use prost::Message;
use tonic::Code;
use tonic_types::StatusExt;

fn language(kinds: &[Kind]) -> Option<String> {
    match kinds.last() {
        Some(Kind::Result(r)) => Some(r.language.clone()),
        _ => None,
    }
}

#[tokio::test]
async fn reattach_returns_the_same_stream() {
    let e = start(settings()).await;
    let id = new_id();
    let mut client = jobs(&e).await;
    let first = client
        .submit(request(&id, "gate"))
        .await
        .unwrap()
        .into_inner();
    let second = client
        .submit(request(&id, "gate"))
        .await
        .unwrap()
        .into_inner();
    let (a, b, ()) = tokio::join!(events(first), events(second), async {
        tokio::time::sleep(Duration::from_millis(100)).await;
        e.gate.add_permits(1);
    });
    assert!(matches!(
        a[0],
        Kind::Accepted(pb::Accepted {
            reattached: false,
            ..
        })
    ));
    assert!(matches!(
        b[0],
        Kind::Accepted(pb::Accepted {
            reattached: true,
            ..
        })
    ));
    assert_eq!(language(&a), Some(format!("done {id}")));
    assert_eq!(language(&a), language(&b));
    assert_eq!(e.runs.load(Ordering::SeqCst), 1, "exactly one job ran");
}

#[tokio::test]
async fn reattach_after_finish_replays_and_get_reads_the_result() {
    let e = start(settings()).await;
    let id = new_id();
    let mut client = jobs(&e).await;
    let first = events(
        client
            .submit(request(&id, "quick"))
            .await
            .unwrap()
            .into_inner(),
    )
    .await;
    let replay = events(
        client
            .submit(request(&id, "quick"))
            .await
            .unwrap()
            .into_inner(),
    )
    .await;
    assert_eq!(replay.len(), 1);
    assert_eq!(language(&replay), language(&first));
    let got = events(
        client
            .get(pb::GetRequest { job_id: id.clone() })
            .await
            .unwrap()
            .into_inner(),
    )
    .await;
    assert_eq!(language(&got), language(&first));
    let err = client
        .get(pb::GetRequest { job_id: new_id() })
        .await
        .unwrap_err();
    assert_eq!(err.code(), Code::NotFound);
    assert_eq!(e.runs.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn cancel_ends_the_stream_and_forget_drops_the_result() {
    let e = start(settings()).await;
    let id = new_id();
    let mut client = jobs(&e).await;
    let stream = client
        .submit(request(&id, "gate"))
        .await
        .unwrap()
        .into_inner();
    tokio::time::sleep(Duration::from_millis(50)).await;
    let reply = client
        .cancel(pb::CancelRequest { job_id: id.clone() })
        .await
        .unwrap();
    assert!(reply.get_ref().found);
    assert!(matches!(
        events(stream).await.last(),
        Some(Kind::Cancelled(_))
    ));
    let unknown = client
        .cancel(pb::CancelRequest { job_id: new_id() })
        .await
        .unwrap();
    assert!(!unknown.get_ref().found);
    let forgot = client
        .forget(pb::ForgetRequest {
            file_ref: "0b9a3b44-1b8e-4d0f-a3c4-7a3e9b2f1c55".into(),
        })
        .await
        .unwrap();
    assert_eq!(forgot.get_ref().results_dropped, 1);
}

#[tokio::test]
async fn holdings_reports_a_file_without_removing_it() {
    let e = start(settings()).await;
    let file_ref = "0b9a3b44-1b8e-4d0f-a3c4-7a3e9b2f1c55".to_owned();
    let mut client = jobs(&e).await;
    let id = new_id();
    let held = |refs: Vec<String>| pb::HoldingsRequest { file_refs: refs };
    events(
        client
            .submit(request(&id, "quick"))
            .await
            .unwrap()
            .into_inner(),
    )
    .await;
    let before = client
        .holdings(held(vec![file_ref.clone()]))
        .await
        .unwrap()
        .into_inner();
    assert_eq!((before.results_held, before.jobs_running), (1, 0));
    let again = client
        .holdings(held(vec![file_ref.clone()]))
        .await
        .unwrap()
        .into_inner();
    assert_eq!(again, before, "Holdings removes nothing");
    let forgot = client
        .forget(pb::ForgetRequest {
            file_ref: file_ref.clone(),
        })
        .await
        .unwrap()
        .into_inner();
    assert_eq!(forgot.results_dropped, before.results_held);
    let after = client
        .holdings(held(vec![file_ref]))
        .await
        .unwrap()
        .into_inner();
    assert_eq!(after, pb::HoldingsResponse::default());
}

#[tokio::test]
async fn holdings_counts_a_running_job_and_refuses_bad_asks() {
    let e = start(settings()).await;
    let mut client = jobs(&e).await;
    let _stream = client
        .submit(request(&new_id(), "gate"))
        .await
        .unwrap()
        .into_inner();
    tokio::time::sleep(Duration::from_millis(50)).await;
    let reply = client
        .holdings(pb::HoldingsRequest {
            file_refs: vec!["0b9a3b44-1b8e-4d0f-a3c4-7a3e9b2f1c55".into()],
        })
        .await
        .unwrap()
        .into_inner();
    assert_eq!(reply.jobs_running, 1);
    let err = client
        .holdings(pb::HoldingsRequest {
            file_refs: vec!["not-a-uuid".into()],
        })
        .await
        .unwrap_err();
    assert_eq!(err.code(), Code::InvalidArgument);
    let too_many = (0..=1000).map(|_| new_id()).collect();
    let err = client
        .holdings(pb::HoldingsRequest {
            file_refs: too_many,
        })
        .await
        .unwrap_err();
    assert_eq!(err.code(), Code::InvalidArgument);
    e.gate.add_permits(1);
}

#[tokio::test]
async fn a_large_result_arrives_in_ordered_chunks() {
    let e = start(settings()).await;
    let id = new_id();
    let mut client = jobs(&e).await;
    let kinds = events(
        client
            .submit(request(&id, "big:20000"))
            .await
            .unwrap()
            .into_inner(),
    )
    .await;
    let mut bytes = Vec::new();
    let mut seq = 0;
    for k in &kinds[1..] {
        let Kind::ResultChunk(c) = k else {
            panic!("expected a chunk, got {k:?}");
        };
        assert_eq!(c.seq, seq);
        seq += 1;
        bytes.extend_from_slice(&c.data);
    }
    assert!(seq >= 5);
    let result = pb::JobResult::decode(bytes.as_slice()).unwrap();
    assert_eq!(result.language.len(), 20000);
}

#[tokio::test]
async fn an_unknown_required_feature_is_a_failed_precondition() {
    let e = start(settings()).await;
    let mut req = request(&new_id(), "quick");
    req.required_features.push("jobs.asr".into());
    let err = jobs(&e).await.submit(req).await.unwrap_err();
    assert_eq!(err.code(), Code::FailedPrecondition);
    let info = err.get_details_error_info().unwrap();
    assert_eq!(info.reason, "ERROR_REASON_UNKNOWN_FEATURE");
    assert_eq!(info.domain, "ot-engine.v1");
    assert_eq!(e.runs.load(Ordering::SeqCst), 0);
}

#[tokio::test]
async fn a_malformed_request_is_an_invalid_argument() {
    let e = start(settings()).await;
    let mut req = request("not-a-uuid", "quick");
    let err = jobs(&e).await.submit(req.clone()).await.unwrap_err();
    assert_eq!(err.code(), Code::InvalidArgument);
    req.job_id = new_id();
    req.priority = pb::Priority::Unspecified.into();
    let err = jobs(&e).await.submit(req).await.unwrap_err();
    assert_eq!(err.code(), Code::InvalidArgument);
}

#[tokio::test]
async fn over_budget_is_resource_exhausted_with_retry_info() {
    let mut s = settings();
    s.admission.max_audio_seconds_in_flight = 15.0;
    let e = start(s).await;
    let mut client = jobs(&e).await;
    let _held = client
        .submit(request(&new_id(), "gate"))
        .await
        .unwrap()
        .into_inner();
    let err = client.submit(request(&new_id(), "gate")).await.unwrap_err();
    assert_eq!(err.code(), Code::ResourceExhausted);
    assert_eq!(
        err.get_details_error_info().unwrap().reason,
        "ERROR_REASON_AUDIO_BUDGET"
    );
    assert_eq!(
        err.get_details_retry_info().unwrap().retry_delay,
        Some(Duration::from_secs(1)),
        "no completion history yet: the 1 s default"
    );
    e.gate.add_permits(1);
}

#[tokio::test]
async fn capacity_reports_contract_features_and_budget() {
    let e = start(settings()).await;
    let reply = admin(&e)
        .await
        .capacity(pb::CapacityRequest {})
        .await
        .unwrap()
        .into_inner();
    assert_eq!(
        reply.contract_version,
        Some(pb::ContractVersion {
            major: ot_engine_proto::CONTRACT_VERSION.0,
            minor: ot_engine_proto::CONTRACT_VERSION.1,
        })
    );
    assert_eq!(
        reply.features,
        vec![
            "admin.capacity",
            "admin.models",
            "jobs.catalog_profile",
            "jobs.diarize",
            "jobs.forget",
            "jobs.holdings",
            "result.chunked"
        ]
    );
    for f in &reply.features {
        assert!(ot_engine_proto::FEATURES.contains(&f.as_str()));
    }
    assert!(reply.free_audio_seconds > 0.0);
    assert_eq!(reply.queue_depth.len(), 3);
    assert!(!reply.engine_id.is_empty());
    assert!(!reply.config_sha256.is_empty());
}
