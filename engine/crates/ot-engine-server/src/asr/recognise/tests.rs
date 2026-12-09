//! The recogniser's routing end to end over fake backends: which model transcribes a file, why,
//! and that a language Parakeet lacks never reaches it. Whisper and Parakeet are
//! `FakeBackend`s with the real catalog descriptors (so the language sets are the real ones).

use std::collections::VecDeque;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_asr::testing::{FakeBackend, FakePcm, job_ctx, word_per_second};
use ot_engine_asr::{
    AsrError, Descriptors, LanguageIdentifier, LanguageScore, PcmSource, WindowSpec,
};
use ot_engine_core::JobCtx;
use ot_engine_proto::v1 as pb;
use ot_engine_vad::testing::ScriptedVad;
use ot_engine_vad::{VadError, VadModel};
use tokio_util::sync::CancellationToken;

use super::*;
use crate::asr::vad::VadSource;
use crate::ingest::JobPcm;

pub(super) type Res = Result<(), Box<dyn std::error::Error>>;

pub(super) struct Speech(pub(super) usize);

impl VadSource for Speech {
    fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
        Ok(Box::new(ScriptedVad::new(vec![0.9; self.0])))
    }
}

/// Answers the languages it is given in order, the last one for every call after.
pub(super) struct ScriptedLid {
    answers: Mutex<VecDeque<LanguageScore>>,
    calls: Mutex<u32>,
}

impl ScriptedLid {
    pub(super) fn new(answers: &[(&str, f32)]) -> Arc<Self> {
        Arc::new(Self {
            answers: Mutex::new(
                answers
                    .iter()
                    .map(|&(code, probability)| LanguageScore {
                        code: code.to_owned(),
                        probability,
                    })
                    .collect(),
            ),
            calls: Mutex::new(0),
        })
    }

    pub(super) fn calls(&self) -> u32 {
        *self.calls.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl LanguageIdentifier for ScriptedLid {
    fn detect(
        &self,
        _ctx: &JobCtx,
        _pcm: PcmSource<'_>,
        _probes: &[WindowSpec],
    ) -> Result<Vec<Vec<LanguageScore>>, AsrError> {
        *self.calls.lock().unwrap_or_else(PoisonError::into_inner) += 1;
        let mut answers = self.answers.lock().unwrap_or_else(PoisonError::into_inner);
        let next = if answers.len() > 1 {
            answers.pop_front()
        } else {
            answers.front().cloned()
        };
        Ok(vec![next.into_iter().collect()])
    }
}

struct Rig {
    recogniser: Recogniser,
    whisper: Arc<FakeBackend>,
    v3: Arc<FakeBackend>,
    lid: Arc<ScriptedLid>,
}

pub(super) fn backend(engine_id: &str) -> Result<Arc<FakeBackend>, Box<dyn std::error::Error>> {
    let descriptor = Descriptors::embedded()?.by_engine_id(engine_id)?.clone();
    Ok(Arc::new(FakeBackend::named(
        descriptor,
        Arc::new(word_per_second),
        64,
        Duration::ZERO,
    )))
}

pub(super) const SECONDS: usize = 200;

fn rig(lid: &[(&str, f32)]) -> Result<Rig, Box<dyn std::error::Error>> {
    let (whisper, v3) = (
        backend("whisper-large-v3-turbo")?,
        backend("parakeet-tdt-0_6b-v3")?,
    );
    let lid = ScriptedLid::new(lid);
    let frames = SECONDS * 16_000 / 512 + 1;
    let vad = Arc::new(VadPool::new(Box::new(Speech(frames)), 1)?);
    let recogniser = Recogniser::new(whisper.clone(), lid.clone(), vad).with_parakeet(
        vec![ParakeetModel::new(
            v3.clone(),
            Served {
                provider: "ot-engine/scriptrs".into(),
                model: "parakeet-tdt-0_6b-v3@test".into(),
            },
        )],
        LidSettings::default(),
    );
    Ok(Rig {
        recogniser,
        whisper,
        v3,
        lid,
    })
}

pub(super) fn request(
    family: pb::AsrFamily,
    language: &str,
    policy: pb::OnUnsupported,
) -> pb::AsrOptions {
    pb::AsrOptions {
        family: family.into(),
        on_unsupported: policy.into(),
        language: language.into(),
        task: pb::AsrTask::Transcribe.into(),
        vad: Some(pb::Vad {
            enabled: true,
            ..Default::default()
        }),
        word_timestamps: true,
        ..Default::default()
    }
}

async fn run(rig: &Rig, req: &pb::AsrOptions) -> Result<Transcript, EngineError> {
    let (ctx, _permit) =
        job_ctx(CancellationToken::new()).map_err(|e| EngineError::Internal(e.to_string()))?;
    let pcm: Arc<dyn JobPcm> = Arc::new(FakePcm::complete(vec![0.1; SECONDS * 16_000]));
    let accepted = rig.recogniser.accept(req)?;
    rig.recogniser
        .run(&ctx, pcm, accepted, Decoding::default())
        .await
}

/// The signal diarization waits for fires once a window is answered, and never for a job that
/// ends before it decodes (here a cancelled one): such a job runs no diarization.
#[tokio::test]
async fn decoding_fires_at_the_first_answered_window_and_not_for_a_job_that_never_decodes() -> Res {
    let rig = rig(&[("de", 0.9)])?;
    let pcm = || -> Arc<dyn JobPcm> { Arc::new(FakePcm::complete(vec![0.1; SECONDS * 16_000])) };
    let req = reroute(pb::AsrFamily::Auto, "");

    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let (decoding, decoded) = Decoding::channel();
    let accepted = rig.recogniser.accept(&req)?;
    let fired = tokio::spawn(decoded);
    rig.recogniser.run(&ctx, pcm(), accepted, decoding).await?;
    assert!(fired.await?.is_ok(), "an answered window fires it");

    let cancel = CancellationToken::new();
    let (ctx, _permit) = job_ctx(cancel.clone())?;
    cancel.cancel();
    let (decoding, mut decoded) = Decoding::channel();
    let accepted = rig.recogniser.accept(&req)?;
    assert!(
        rig.recogniser
            .run(&ctx, pcm(), accepted, decoding)
            .await
            .is_err()
    );
    assert!(
        decoded.try_recv().is_err(),
        "a job that never decoded does not fire it"
    );
    Ok(())
}

fn reroute(family: pb::AsrFamily, language: &str) -> pb::AsrOptions {
    request(family, language, pb::OnUnsupported::Reroute)
}

#[tokio::test]
async fn auto_runs_parakeet_for_a_language_it_has() -> Res {
    let rig = rig(&[("de", 0.9)])?;
    let t = run(&rig, &reroute(pb::AsrFamily::Auto, "")).await?;
    assert_eq!(
        (t.reason.as_str(), t.language.as_str()),
        ("auto_speed", "de")
    );
    assert_eq!(
        t.served.map(|s| s.model).as_deref(),
        Some("parakeet-tdt-0_6b-v3@test")
    );
    assert!(rig.whisper.submitted().is_empty(), "Whisper ran no window");
    assert!(!rig.v3.submitted().is_empty());
    assert!(!t.segments.is_empty() && t.segments.iter().all(|s| !s.words.is_empty()));
    Ok(())
}

/// The rule the whole lane exists for: whichever way Parakeet is asked for, a confident
/// language outside its 25 never reaches it, and Whisper decodes in that language.
#[tokio::test]
async fn a_language_parakeet_lacks_goes_to_whisper_whether_auto_or_parakeet_was_asked() -> Res {
    for family in [pb::AsrFamily::Auto, pb::AsrFamily::Parakeet] {
        for code in ["ja", "zh", "ar", "hi", "ko"] {
            let rig = rig(&[(code, 0.95)])?;
            let t = run(&rig, &reroute(family, "")).await?;
            assert_eq!(t.reason, "lid_unsupported_language", "{family:?} {code}");
            assert_eq!(t.language, code);
            assert!(t.served.is_none(), "Whisper's provenance");
            assert!(
                rig.v3.submitted().is_empty(),
                "{family:?} {code} reached Parakeet"
            );
            assert!(!rig.whisper.submitted().is_empty());
            assert_eq!(rig.lid.calls(), 1, "one identification, reused by Whisper");
        }
    }
    Ok(())
}

#[tokio::test]
async fn the_fail_policy_refuses_instead_of_rerouting() -> Res {
    let rig = rig(&[("ja", 0.95)])?;
    let req = request(pb::AsrFamily::Parakeet, "", pb::OnUnsupported::Fail);
    let refused = run(&rig, &req).await;
    assert!(
        matches!(refused, Err(EngineError::InvalidArgument(_))),
        "{refused:?}"
    );
    assert!(rig.v3.submitted().is_empty() && rig.whisper.submitted().is_empty());
    Ok(())
}

#[tokio::test]
async fn a_language_the_request_names_and_parakeet_lacks_is_not_even_probed() -> Res {
    let rig = rig(&[("de", 1.0)])?;
    let t = run(&rig, &reroute(pb::AsrFamily::Auto, "ja")).await?;
    assert_eq!(t.reason, "auto_language_not_supported");
    assert_eq!(t.language, "ja");
    assert_eq!(rig.lid.calls(), 0);
    assert!(rig.v3.submitted().is_empty());
    Ok(())
}

#[tokio::test]
async fn whisper_asked_for_never_identifies_a_language_it_was_told() -> Res {
    let rig = rig(&[("de", 1.0)])?;
    let t = run(&rig, &reroute(pb::AsrFamily::Whisper, "en")).await?;
    assert_eq!(
        (t.reason.as_str(), t.language.as_str()),
        ("user_choice", "en")
    );
    assert_eq!(rig.lid.calls(), 0);
    assert!(rig.v3.submitted().is_empty());
    Ok(())
}

#[tokio::test]
async fn an_unsure_identification_goes_to_whisper() -> Res {
    let rig = rig(&[("de", 0.2)])?;
    let t = run(&rig, &reroute(pb::AsrFamily::Auto, "")).await?;
    assert_eq!(t.reason, "lid_low_confidence");
    assert!(t.served.is_none() && rig.v3.submitted().is_empty());
    Ok(())
}

#[tokio::test]
async fn probes_spread_over_the_recording_overturn_a_route_to_parakeet_once() -> Res {
    // English at the start, then Japanese at 25 % and 50 %, English at 75 %.
    let rig = rig(&[("en", 0.9), ("ja", 0.9), ("ja", 0.9), ("en", 0.9)])?;
    let t = run(&rig, &reroute(pb::AsrFamily::Auto, "")).await?;
    assert_eq!(t.reason, "lid_recheck");
    assert!(t.served.is_none());
    assert!(
        rig.v3.submitted().is_empty(),
        "nothing was decoded on Parakeet"
    );
    assert_eq!(rig.lid.calls(), 4, "probe 0 and three verify probes");

    let quiet = rig_with_probes(&[("en", 0.9), ("ja", 0.9), ("en", 0.9), ("en", 0.9)], 3)?;
    let t = run(&quiet, &reroute(pb::AsrFamily::Auto, "")).await?;
    assert_eq!(t.reason, "auto_speed", "one probe of three is not most");
    Ok(())
}

fn rig_with_probes(
    lid: &[(&str, f32)],
    verify_probes: u32,
) -> Result<Rig, Box<dyn std::error::Error>> {
    let mut r = rig(lid)?;
    r.recogniser = r.recogniser.with_parakeet(
        vec![ParakeetModel::new(
            r.v3.clone(),
            Served {
                provider: "ot-engine/scriptrs".into(),
                model: "parakeet-tdt-0_6b-v3@test".into(),
            },
        )],
        LidSettings {
            verify_probes,
            ..LidSettings::default()
        },
    );
    Ok(r)
}

#[tokio::test]
async fn no_verify_probes_means_one_identification() -> Res {
    let rig = rig_with_probes(&[("en", 0.9), ("ja", 0.9)], 0)?;
    let t = run(&rig, &reroute(pb::AsrFamily::Auto, "")).await?;
    assert_eq!(t.reason, "auto_speed");
    assert_eq!(rig.lid.calls(), 1);
    Ok(())
}

#[tokio::test]
async fn parakeet_asked_for_decodes_in_the_identified_language() -> Res {
    let rig = rig(&[("fr", 0.9)])?;
    let t = run(&rig, &reroute(pb::AsrFamily::Parakeet, "")).await?;
    assert_eq!(
        (t.language.as_str(), t.reason.as_str()),
        ("fr", "user_choice")
    );
    Ok(())
}

/// A Whisper model no VRAM budget can hold is refused when the request is read, before the job
/// decodes or diarizes anything (GPUM: the file was diarized, then refused as `queue_full` after
/// the 30 s load wait, and the diarization was thrown away).
#[test]
fn a_whisper_model_that_no_budget_can_hold_is_refused_when_the_request_is_read() -> Res {
    let descriptor = Descriptors::embedded()?
        .by_engine_id("whisper-large-v3-turbo")?
        .clone();
    let whisper = Arc::new(
        FakeBackend::named(descriptor, Arc::new(word_per_second), 64, Duration::ZERO)
            .refusing_admission("it needs 3167 MiB of VRAM; the budget for leases is 2597 MiB"),
    );
    let vad = Arc::new(VadPool::new(Box::new(Speech(1)), 1)?);
    let recogniser = Recogniser::new(whisper.clone(), ScriptedLid::new(&[("en", 0.9)]), vad);
    let refused = recogniser.accept(&reroute(pb::AsrFamily::Auto, ""));
    assert!(
        matches!(
            refused,
            Err(EngineError::ResourceExhausted {
                reason: ot_engine_core::RejectReason::DeviceBytes,
                ..
            })
        ),
        "{refused:?}"
    );
    assert!(whisper.submitted().is_empty());
    Ok(())
}

/// Live sessions re-decode on the models batch jobs run on: installing a recogniser gives the
/// live part its Whisper model and its default Parakeet model, each under its own family, so a
/// Parakeet session has a decoder to start.
#[test]
fn installing_a_recogniser_gives_live_sessions_whisper_and_the_default_parakeet() -> Res {
    let rig = rig(&[("en", 0.9)])?;
    let mut components = crate::routes::Components::default();
    crate::asr::install(
        &mut components,
        crate::asr::AsrWiring {
            recogniser: Arc::new(rig.recogniser),
            model: "whisper-large-v3-turbo@test".into(),
            ingest: None,
            sizes: crate::diar::PipelineSizes {
                head: 1,
                decode_diar: 1,
                diar_post: 1,
                diar_workers: 1,
                embed_workers: 1,
                ingest_workers: 1,
            },
            align: crate::align::Alignment::default(),
        },
    );
    let live: Vec<(ot_engine_asr::Family, String)> = components
        .live_asr
        .iter()
        .map(|s| {
            let d = s.backend.descriptor();
            (d.family, d.engine_id.clone())
        })
        .collect();
    assert_eq!(
        live,
        [
            (
                ot_engine_asr::Family::Whisper,
                "whisper-large-v3-turbo".to_owned()
            ),
            (
                ot_engine_asr::Family::Parakeet,
                "parakeet-tdt-0_6b-v3".to_owned()
            ),
        ]
    );
    Ok(())
}

/// Parakeet's waiter threads finish a job's slices in whatever order the device does (an
/// 839 s English file failed with `window 5 arrived where 4 was due`). This backend answers
/// through a `FakeBackend` and hands each batch's results back last first, as `submit`'s
/// contract allows ("results arrive on `work.sink` in any order").
struct LastFirst(Arc<FakeBackend>);

impl AsrBackend for LastFirst {
    fn descriptor(&self) -> &ModelDescriptor {
        self.0.descriptor()
    }

    fn capabilities(&self) -> &ot_engine_asr::AsrCapabilities {
        self.0.capabilities()
    }

    fn planner(&self, opts: &AsrOptions) -> Box<dyn ot_engine_asr::WindowPlanner> {
        self.0.planner(opts)
    }

    fn submit(
        &self,
        ctx: &JobCtx,
        pcm: PcmSource<'_>,
        opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError> {
        let Submission { windows, sink } = work;
        let n = windows.len();
        let (inner, mut answers) = window_channel(n);
        self.0.submit(
            ctx,
            pcm,
            opts,
            Submission {
                windows,
                sink: inner,
            },
        )?;
        std::thread::spawn(move || {
            let mut all: Vec<_> = std::iter::from_fn(|| answers.blocking_recv())
                .take(n)
                .collect();
            all.reverse();
            for outcome in all {
                // A closed sink means the job ended; its results are not wanted.
                let _ = sink.blocking_send(outcome);
            }
        });
        Ok(())
    }
}

#[tokio::test]
async fn windows_a_backend_answers_out_of_order_come_back_in_window_order() -> Res {
    let rig = rig(&[("en", 0.9)])?;
    let in_order = run(&rig, &reroute(pb::AsrFamily::Parakeet, "")).await?;

    let shuffled = rig.recogniser.with_parakeet(
        vec![ParakeetModel::new(
            Arc::new(LastFirst(backend("parakeet-tdt-0_6b-v3")?)),
            Served {
                provider: "ot-engine/scriptrs".into(),
                model: "parakeet-tdt-0_6b-v3@test".into(),
            },
        )],
        LidSettings::default(),
    );
    let rig = Rig {
        recogniser: shuffled,
        ..rig
    };
    let t = run(&rig, &reroute(pb::AsrFamily::Parakeet, "")).await?;
    let starts = |t: &Transcript| t.segments.iter().map(|s| s.start_s).collect::<Vec<_>>();
    assert!(starts(&in_order).len() > 2, "the file has several windows");
    assert_eq!(starts(&t), starts(&in_order), "the same segments, in order");
    Ok(())
}

fn empty_window(index: u32) -> ot_engine_asr::WindowOutcome {
    Ok(WindowResult {
        index,
        segments: ot_engine_asr::CheckedSegments::default(),
        language: None,
        mean_token_confidence: 0.9,
        stats: ot_engine_asr::WindowStats::default(),
        alignatt: None,
    })
}

/// Reordering is for results the contract allows; one the backend answers twice, or an index
/// past the job's windows, is a broken backend and fails the job instead of being dropped.
#[tokio::test]
async fn a_window_answered_twice_or_out_of_range_fails_the_job() -> Res {
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    for indexes in [[1, 1, 0], [0, 3, 1]] {
        let (sink, mut stream) = window_channel(3);
        for index in indexes {
            sink.send(empty_window(index)).await?;
        }
        drop(sink);
        let got = in_window_order(&mut stream, 3, &ctx, &Decoding::default()).await;
        assert!(
            matches!(&got, Err(EngineError::Internal(m)) if m.contains("arrived twice or outside")),
            "{indexes:?}: {got:?}"
        );
    }
    let (sink, mut stream) = window_channel(3);
    for index in [2, 0] {
        sink.send(empty_window(index)).await?;
    }
    drop(sink);
    let got = in_window_order(&mut stream, 3, &ctx, &Decoding::default()).await;
    assert!(
        matches!(&got, Err(EngineError::Unavailable(m)) if m.contains("after 1 of 3")),
        "a gap is reported, not papered over: {got:?}"
    );
    Ok(())
}
