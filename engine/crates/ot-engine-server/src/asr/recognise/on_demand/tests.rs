//! A job that names an on-demand Whisper model runs on that model, not the slot's, and is
//! reported under its name; over fake backends with the real catalog descriptors.

use std::sync::Arc;

use ot_engine_asr::testing::{FakeBackend, FakePcm, job_ctx};
use ot_engine_core::EngineError;
use ot_engine_proto::v1 as pb;
use tokio_util::sync::CancellationToken;

use super::super::tests::{Res, SECONDS, ScriptedLid, Speech, backend, request};
use super::super::{
    LidSettings, ParakeetModel, Recogniser, Served, Transcript, VadPool, WhisperModel,
};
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
        matches!(unknown, Err(EngineError::ModelNotServed(_))),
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

/// An engine with the slot, Whisper small on demand and Parakeet v3, whose small model
/// identifies the audio as `small_says`.
fn routed_rig(small_says: &str) -> Result<(Rig, Arc<FakeBackend>), Box<dyn std::error::Error>> {
    let mut rig = rig()?;
    let small_lid = ScriptedLid::new(&[(small_says, 0.9)]);
    let v3 = backend("parakeet-tdt-0_6b-v3")?;
    let vad = Arc::new(VadPool::new(
        Box::new(Speech(SECONDS * 16_000 / 512 + 1)),
        1,
    )?);
    rig.recogniser = Recogniser::new(rig.slot.clone(), rig.slot_lid.clone(), vad)
        .with_on_demand(vec![WhisperModel::new(
            rig.small.clone(),
            small_lid.clone(),
            Served {
                provider: "ot-engine/native".into(),
                model: "whisper-small@test".into(),
            },
        )])
        .with_parakeet(
            vec![ParakeetModel::new(
                v3.clone(),
                Served {
                    provider: "ot-engine/scriptrs".into(),
                    model: "parakeet-tdt-0_6b-v3@test".into(),
                },
            )],
            LidSettings::default(),
        );
    rig.small_lid = small_lid;
    Ok((rig, v3))
}

/// Family AUTO with the deployment's Whisper named in `whisper_model`, nothing in `model`.
fn routed(whisper: &str) -> pb::AsrOptions {
    pb::AsrOptions {
        whisper_model: whisper.into(),
        ..request(pb::AsrFamily::Auto, "", pb::OnUnsupported::Reroute)
    }
}

#[tokio::test]
async fn a_routed_job_runs_the_chosen_whisper_and_never_the_slots_model() -> Res {
    // A language Parakeet lacks: the chosen Whisper transcribes it.
    let (rig, v3) = routed_rig("ja")?;
    let t = run(&rig, &routed("whisper-small")).await?;
    assert_eq!(t.reason, "lid_unsupported_language");
    assert_eq!(
        t.served.map(|s| s.model).as_deref(),
        Some("whisper-small@test")
    );
    assert!(
        !rig.small.submitted().is_empty(),
        "the chosen model decoded"
    );
    assert!(rig.slot.submitted().is_empty() && v3.submitted().is_empty());
    assert_eq!(rig.slot_lid.calls(), 0, "the slot identified nothing");
    // A language Parakeet speaks still goes to Parakeet: the routing is kept.
    let (rig, v3) = routed_rig("de")?;
    let t = run(&rig, &routed("whisper-small")).await?;
    assert_eq!(t.reason, "auto_speed");
    assert!(!v3.submitted().is_empty());
    assert!(rig.small.submitted().is_empty() && rig.slot.submitted().is_empty());
    assert_eq!(rig.slot_lid.calls(), 0);
    assert!(
        rig.small_lid.calls() > 0,
        "the chosen model identified the language"
    );
    Ok(())
}

#[tokio::test]
async fn a_chosen_whisper_that_is_not_served_fails_and_nothing_else_runs() -> Res {
    let (routed_engine, v3) = routed_rig("ja")?;
    let refused = run(&routed_engine, &routed("whisper-medium")).await;
    assert!(
        matches!(refused, Err(EngineError::ModelNotServed(_))),
        "{refused:?}"
    );
    assert!(routed_engine.slot.submitted().is_empty());
    assert!(routed_engine.small.submitted().is_empty() && v3.submitted().is_empty());
    // A translation the chosen model cannot do is refused, not run on the slot.
    let english = pb::AsrOptions {
        task: pb::AsrTask::Translate.into(),
        ..routed("whisper-medium.en")
    };
    let refused = run(&rig()?, &english).await;
    assert!(
        matches!(refused, Err(EngineError::InvalidArgument(_))),
        "{refused:?}"
    );
    Ok(())
}

/// Live Whisper runs on the model the session names (the deployment's chosen model, the token's
/// `wm`), with that model's language identification, whatever model the last job ran on: a file
/// that asks for another model by name does not move a live session. A session that names none, or
/// a model the engine does not serve, runs on the slot's model.
#[test]
fn live_whisper_runs_the_model_the_session_names_not_the_last_jobs() -> Res {
    let rig = rig()?;
    let pick = rig.recogniser.live_whisper();
    let id = |name: Option<&str>| pick(name).0.descriptor().engine_id.clone();
    assert_eq!(id(None), "whisper-large-v3-turbo", "none named: the slot");
    assert_eq!(id(Some("whisper-small")), "whisper-small");
    let (_, lid) = pick(Some("whisper-small"));
    assert!(Arc::ptr_eq(
        &lid,
        &(rig.small_lid.clone() as Arc<dyn ot_engine_asr::LanguageIdentifier>)
    ));
    rig.recogniser
        .accept(&named("whisper-small", "en", pb::AsrTask::Transcribe))?;
    assert_eq!(
        id(None),
        "whisper-large-v3-turbo",
        "a job does not move a session"
    );
    assert_eq!(id(Some("whisper-large-v3-turbo")), "whisper-large-v3-turbo");
    rig.recogniser.accept(&named(
        "whisper-large-v3-turbo",
        "en",
        pb::AsrTask::Transcribe,
    ))?;
    assert_eq!(id(Some("whisper-small")), "whisper-small");
    assert_eq!(
        id(Some("whisper-medium")),
        "whisper-large-v3-turbo",
        "a model the engine does not serve: the slot"
    );
    Ok(())
}

/// A job that runs the deployment's choice (`deployment_choice`) marks the model it ran as the one
/// the card keeps; a model a file names by itself never moves it, whichever model ran.
#[tokio::test]
async fn only_a_job_that_runs_the_deployments_choice_marks_the_kept_model() -> Res {
    let rig = rig()?;
    let chosen = |model: &str| pb::AsrOptions {
        deployment_choice: true,
        ..named(model, "en", pb::AsrTask::Transcribe)
    };
    run(
        &rig,
        &named("whisper-medium.en", "en", pb::AsrTask::Transcribe),
    )
    .await?;
    assert_eq!(rig.english.kept(), 0, "a per-file model is not kept");
    run(&rig, &chosen("whisper-small")).await?;
    assert_eq!((rig.small.kept(), rig.slot.kept()), (1, 0));
    run(
        &rig,
        &named("whisper-large-v3-turbo", "en", pb::AsrTask::Transcribe),
    )
    .await?;
    assert_eq!(
        rig.slot.kept(),
        0,
        "a per-file job does not move the kept model"
    );
    run(&rig, &chosen("whisper-large-v3-turbo")).await?;
    assert_eq!(
        rig.slot.kept(),
        1,
        "a default job on another model moves it"
    );
    Ok(())
}
