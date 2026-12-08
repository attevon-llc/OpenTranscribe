//! The catalog profile on the gRPC surface: a `hosted` floor or a `hosted` job refuses a model
//! whose licence forbids commercial use with `FAILED_PRECONDITION` / `MODEL_NOT_OFFERED`, before
//! the job is queued. The OpenAI-compatible facade is held to the same rule in
//! `openai_transcriptions.rs`.

mod common;

use common::{jobs, new_id, request, settings, start};
use ot_engine_config::CatalogProfile;
use ot_engine_proto::v1 as pb;
use tonic::Code;
use tonic_types::StatusExt;

const RESTRICTED: &str = "whisper-crisperwhisper";
const OFFERED: &str = "whisper-large-v3-turbo";

fn asking(model: &str, profile: pb::CatalogProfile) -> pb::SubmitRequest {
    let mut req = request(&new_id(), model);
    req.set_catalog_profile(profile);
    req
}

#[tokio::test]
async fn a_hosted_floor_refuses_a_restricted_model_before_queueing() {
    let mut s = settings();
    s.config.catalog.profile = CatalogProfile::Hosted;
    let e = start(s).await;
    let err = jobs(&e)
        .await
        .submit(asking(RESTRICTED, pb::CatalogProfile::Unspecified))
        .await
        .unwrap_err();
    assert_eq!(err.code(), Code::FailedPrecondition);
    assert_eq!(
        err.get_details_error_info().unwrap().reason,
        "ERROR_REASON_MODEL_NOT_OFFERED"
    );
    assert_eq!(
        e.runs.load(std::sync::atomic::Ordering::SeqCst),
        0,
        "refused before any stage ran"
    );
}

#[tokio::test]
async fn a_hosted_job_tightens_a_self_hosted_engine() {
    let e = start(settings()).await;
    let err = jobs(&e)
        .await
        .submit(asking(RESTRICTED, pb::CatalogProfile::Hosted))
        .await
        .unwrap_err();
    assert_eq!(err.code(), Code::FailedPrecondition);
    assert_eq!(
        err.get_details_error_info().unwrap().reason,
        "ERROR_REASON_MODEL_NOT_OFFERED"
    );
}

#[tokio::test]
async fn a_job_cannot_loosen_a_hosted_floor() {
    let mut s = settings();
    s.config.catalog.profile = CatalogProfile::Hosted;
    let e = start(s).await;
    let err = jobs(&e)
        .await
        .submit(asking(RESTRICTED, pb::CatalogProfile::SelfHosted))
        .await
        .unwrap_err();
    assert_eq!(err.code(), Code::FailedPrecondition);
}

#[tokio::test]
async fn a_self_hosted_engine_accepts_the_restricted_model_and_a_hosted_one_the_offered() {
    let e = start(settings()).await;
    let mut client = jobs(&e).await;
    client
        .submit(asking(RESTRICTED, pb::CatalogProfile::SelfHosted))
        .await
        .unwrap();
    client
        .submit(asking(OFFERED, pb::CatalogProfile::Hosted))
        .await
        .unwrap();
}
