//! A job that names an on-demand Whisper model runs on that model, not the slot's, and is
//! reported under its name; over fake backends with the real catalog descriptors.

use std::sync::Arc;

use ot_engine_asr::testing::{FakeBackend, FakePcm, job_ctx};
use ot_engine_core::EngineError;
use ot_engine_proto::v1 as pb;
use tokio_util::sync::CancellationToken;

use super::super::tests::{Res, SECONDS, ScriptedLid, Speech, backend, request};
use super::super::{Recogniser, Served, Transcript, VadPool, WhisperModel};
use crate::ingest::JobPcm;

struct Rig {
    recogniser: Recogniser,
    slot: Arc<FakeBackend>,
    small: Arc<FakeBackend>,
    english: Arc<FakeBackend>,
    slot_lid: Arc<ScriptedLid>,
    small_lid: Arc<ScriptedLid>,
}

fn rig() -> Result<Rig, Box<dyn std::error::Error>> {
    let (slot, small, english) = (
        backend("whisper-large-v3-turbo")?,
        backend("whisper-small")?,
        backend("whisper-medium.en")?,
    );
    let (slot_lid, small_lid) = (
        ScriptedLid::new(&[("de", 0.9)]),
        ScriptedLid::new(&[("fr", 0.9)]),
    );
    let vad = Arc::new(VadPool::new(
        Box::new(Speech(SECONDS * 16_000 / 512 + 1)),
        1,
    )?);
    let served = |model: &str| Served {
        provider: "ot-engine/native".into(),
        model: format!("{model}@test"),
    };
    let recogniser = Recogniser::new(slot.clone(), slot_lid.clone(), vad).with_on_demand(vec![
        WhisperModel::new(small.clone(), small_lid.clone(), served("whisper-small")),
        WhisperModel::new(
            english.clone(),
            ScriptedLid::new(&[("ja", 1.0)]),
            served("whisper-medium.en"),
        ),
    ]);
    Ok(Rig {
        recogniser,
        slot,
        small,
        english,
        slot_lid,
        small_lid,
    })
}

fn named(model: &str, language: &str, task: pb::AsrTask) -> pb::AsrOptions {
    pb::AsrOptions {
        model: model.into(),
        task: task.into(),
        ..request(pb::AsrFamily::Whisper, language, pb::OnUnsupported::Fail)
    }
}

async fn run(rig: &Rig, req: &pb::AsrOptions) -> Result<Transcript, EngineError> {
    let (ctx, _permit) =
        job_ctx(CancellationToken::new()).map_err(|e| EngineError::Internal(e.to_string()))?;
    let pcm: Arc<dyn JobPcm> = Arc::new(FakePcm::complete(vec![0.1; SECONDS * 16_000]));
    let accepted = rig.recogniser.accept(req)?;
    rig.recogniser
        .run(&ctx, pcm, accepted, crate::asr::Decoding::default())
        .await
}

#[tokio::test]
async fn a_named_model_runs_on_that_model_with_its_own_language_identification() -> Res {
    let rig = rig()?;
    let t = run(&rig, &named("whisper-small", "", pb::AsrTask::Transcribe)).await?;
    assert_eq!(
        (t.reason.as_str(), t.language.as_str()),
        ("user_choice", "fr")
    );
    assert_eq!(
        t.served.map(|s| s.model).as_deref(),
        Some("whisper-small@test")
    );
    assert!(!rig.small.submitted().is_empty(), "the named model decoded");
    assert!(
        rig.slot.submitted().is_empty(),
        "the slot's model decoded nothing"
    );
    assert_eq!((rig.small_lid.calls(), rig.slot_lid.calls()), (1, 0));
    assert!(!t.segments.is_empty() && t.segments.iter().all(|s| !s.words.is_empty()));
    Ok(())
}

#[tokio::test]
async fn an_english_only_model_decodes_english_without_identifying() -> Res {
    let rig = rig()?;
    let t = run(
        &rig,
        &named("whisper-medium.en", "", pb::AsrTask::Transcribe),
    )
    .await?;
    assert_eq!(t.language, "en");
    assert!(!rig.english.submitted().is_empty());
    assert_eq!(rig.slot_lid.calls(), 0);
    Ok(())
}

#[tokio::test]
async fn an_english_only_model_asked_for_another_language_decodes_english_and_says_so() -> Res {
    let rig = rig()?;
    let t = run(
        &rig,
        &named("whisper-medium.en", "de", pb::AsrTask::Transcribe),
    )
    .await?;
    assert_eq!(
        t.language, "en",
        "not labelled with a language it was not decoded in"
    );
    assert_eq!(t.warnings, ["language_forced:de"]);
    let english = run(
        &rig,
        &named("whisper-medium.en", "en", pb::AsrTask::Transcribe),
    )
    .await?;
    assert!(english.warnings.is_empty(), "{:?}", english.warnings);
    // A multilingual model keeps the language it was told.
    let small = run(&rig, &named("whisper-small", "de", pb::AsrTask::Transcribe)).await?;
    assert_eq!((small.language.as_str(), small.warnings.len()), ("de", 0));
    Ok(())
}

#[tokio::test]
async fn what_the_named_model_cannot_do_is_refused_and_an_unknown_model_is_not_served() -> Res {
    let rig = rig()?;
    let translate = run(
        &rig,
        &named("whisper-medium.en", "", pb::AsrTask::Translate),
    )
    .await;
    assert!(
        matches!(translate, Err(EngineError::InvalidArgument(_))),
        "{translate:?}"
    );
    let parakeet = pb::AsrOptions {
        family: pb::AsrFamily::Parakeet.into(),
        ..named("whisper-small", "", pb::AsrTask::Transcribe)
    };
    let refused = run(&rig, &parakeet).await;
    assert!(
        matches!(refused, Err(EngineError::InvalidArgument(_))),
        "{refused:?}"
    );
    let unknown = run(&rig, &named("whisper-huge", "", pb::AsrTask::Transcribe)).await;
    assert!(
        matches!(unknown, Err(EngineError::FailedPrecondition(_))),
        "{unknown:?}"
    );
    assert!(rig.small.submitted().is_empty() && rig.slot.submitted().is_empty());
    Ok(())
}

#[tokio::test]
async fn the_slots_model_still_runs_by_name_and_by_default() -> Res {
    let rig = rig()?;
    let t = run(
        &rig,
        &named("whisper-large-v3-turbo", "en", pb::AsrTask::Transcribe),
    )
    .await?;
    assert!(t.served.is_none(), "the slot's provenance");
    let t = run(&rig, &named("", "en", pb::AsrTask::Transcribe)).await?;
    assert!(t.served.is_none());
    assert!(rig.small.submitted().is_empty());
    Ok(())
}
