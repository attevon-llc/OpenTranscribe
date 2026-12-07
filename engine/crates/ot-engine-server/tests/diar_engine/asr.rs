//! Speech recognition through `JobsService.Submit`: a Whisper request reaches the native backend (the
//! synthetic Whisper of `ot-whisper`'s fixtures on the FP32 host lane, its VAD the Silero
//! probabilities recorded for the same audio), alone and beside diarization, through L1-D's real
//! ingest of `backend/tests/fixtures/media/sample_short.wav`. The synthetic model's words are not
//! language; what is checked is the routing, the result and its provenance.

#![cfg(feature = "whisper-cpu")]
#![expect(
    clippy::expect_used,
    clippy::panic,
    reason = "helpers outside #[test] functions; a failed expect is a failed test"
)]

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use ot_engine_asr::Descriptors;
use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper, TOKENIZER_FILE,
};
use ot_engine_diar::GenderClassifier;
use ot_engine_gpu::batcher::BatcherConfig;
use ot_engine_proto::v1 as pb;
use ot_engine_server::asr::{Recogniser, VadPool, VadSource};
use ot_engine_vad::testing::ScriptedVad;
use ot_engine_vad::{VadError, VadModel};
use ot_whisper::export::{ExportOptions, export_whisper};
use ot_whisper::manifest::WeightDtype;

use crate::common::{Bearer, SECRET, events, new_id};
use crate::harness::{CountingGender, DiarEngine, Options, start};

fn repo() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..")
}

/// The recorded Silero v6 probabilities of sample_short.wav.
struct Recorded(Vec<f32>);

impl VadSource for Recorded {
    fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
        Ok(Box::new(ScriptedVad::new(self.0.clone())))
    }
}

fn recorded() -> Recorded {
    let path =
        repo().join("engine/crates/ot-engine-vad/tests/fixtures/silero_v6_sample_short.json");
    let doc: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(path).expect("fixture")).expect("json");
    let probs = doc["probs"]
        .as_array()
        .expect("probs")
        .iter()
        .map(|p| p.as_f64().expect("prob") as f32)
        .collect();
    Recorded(probs)
}

/// The synthetic model exported into `dir`, loaded on the host lane, as a recogniser.
fn recogniser(dir: &Path) -> Arc<Recogniser> {
    let src = repo().join("engine/crates/ot-whisper/tests/fixtures/synth/model");
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some("opentranscribe/synthetic-whisper".into()),
        revision: Some("fixture".into()),
        license: "NOASSERTION".into(),
    };
    export_whisper(&src, dir, &options).expect("export");
    std::fs::copy(src.join(TOKENIZER_FILE), dir.join(TOKENIZER_FILE)).expect("tokenizer");
    let descriptor = Descriptors::embedded()
        .expect("descriptors")
        .by_engine_id("whisper-large-v3-turbo")
        .expect("turbo")
        .clone();
    let config = NativeConfig {
        dir: dir.to_path_buf(),
        device: NativeDevice::Host,
        sizes: LaneSizes {
            groups: 2,
            width: 2,
            steps_per_check: 8,
        },
        batcher: BatcherConfig {
            preferred_batch_sizes: Vec::new(),
            max_batch: 4,
            max_queue_delay: Duration::ZERO,
            max_queue_size: 64,
            live_open_max_batch: 1,
            backfill_min_share: 0.0,
        },
        budget: Budget::default(),
        residence: NativeResidence::Fixed,
    };
    let whisper =
        Arc::new(NativeWhisper::start(descriptor, &config, Arc::new(|_| {})).expect("load"));
    let vad = VadPool::new(Box::new(recorded()), 2).expect("vad");
    Arc::new(Recogniser::new(whisper.clone(), whisper, Arc::new(vad)))
}

struct Fixture {
    engine: DiarEngine,
    audio: String,
    _dir: tempfile::TempDir,
}

async fn engine() -> Fixture {
    engine_with_gender(None).await
}

async fn engine_with_gender(gender: Option<Arc<dyn GenderClassifier>>) -> Fixture {
    engine_with(gender, None).await
}

/// The decoder slots the defaults leave pending, and the pinned ffmpeg a host without
/// `/opt/ffmpeg` names in `OT_ENGINE_TEST_FFMPEG`.
fn decode_settings(settings: &mut ot_engine_server::settings::Settings) {
    settings.config.decode.concurrency = ot_engine_config::Resolvable::Value(2);
    if let Ok(path) = std::env::var("OT_ENGINE_TEST_FFMPEG") {
        settings.config.decode.ffmpeg_path = path;
    }
}

async fn engine_with(
    gender: Option<Arc<dyn GenderClassifier>>,
    align_en: Option<PathBuf>,
) -> Fixture {
    engine_serving(gender, align_en, false).await
}

async fn engine_serving(
    gender: Option<Arc<dyn GenderClassifier>>,
    align_en: Option<PathBuf>,
    media: bool,
) -> Fixture {
    let dir = tempfile::tempdir().expect("tempdir");
    let wav = dir.path().join("sample_short.wav");
    std::fs::copy(
        repo().join("backend/tests/fixtures/media/sample_short.wav"),
        &wav,
    )
    .expect("wav");
    let model = dir.path().join("model");
    std::fs::create_dir_all(&model).expect("model dir");
    let asr = tokio::task::spawn_blocking(move || recogniser(&model))
        .await
        .expect("load task");
    let engine = start(Options {
        scratch: Some(dir.path().to_path_buf()),
        asr: Some(asr),
        gender,
        align_en,
        media,
        settings: decode_settings,
        ..Options::default()
    })
    .await;
    Fixture {
        engine,
        audio: wav.display().to_string(),
        _dir: dir,
    }
}

fn whisper(path: &str, diarize: bool) -> pb::SubmitRequest {
    pb::SubmitRequest {
        job_id: new_id(),
        file_ref: "4d6f1c1e-62f5-4a53-9a31-2c8f0e7b9d10".into(),
        source: Some(pb::Source {
            location: Some(pb::source::Location::ScratchPath(path.into())),
        }),
        priority: pb::Priority::Bulk.into(),
        asr: Some(pb::AsrOptions {
            family: pb::AsrFamily::Whisper.into(),
            model: "whisper-large-v3-turbo".into(),
            on_unsupported: pb::OnUnsupported::Fail.into(),
            language: "en".into(),
            beam: 2,
            vad: Some(pb::Vad {
                enabled: true,
                onset: Some(0.5),
                min_silence_ms: Some(160),
                speech_pad_ms: Some(30),
                ..Default::default()
            }),
            word_timestamps: true,
            ..Default::default()
        }),
        diarization: Some(pb::DiarizationOptions {
            enabled: diarize,
            ..Default::default()
        }),
        assembly: Some(pb::AssemblyOptions {
            mode: pb::AssemblyMode::Raw.into(),
            ..Default::default()
        }),
        ..Default::default()
    }
}

async fn outcome(e: &DiarEngine, req: pb::SubmitRequest) -> pb::job_event::Kind {
    let mut c = pb::jobs_service_client::JobsServiceClient::with_interceptor(
        e.channel().await,
        Bearer(SECRET),
    );
    let ev = events(c.submit(req).await.expect("submit").into_inner()).await;
    ev.last().cloned().expect("an event")
}

async fn result(e: &DiarEngine, req: pb::SubmitRequest) -> pb::JobResult {
    match outcome(e, req).await {
        pb::job_event::Kind::Result(r) => *r,
        other => panic!("expected a result, got {other:?}"),
    }
}

fn assert_transcript(r: &pb::JobResult) {
    assert_eq!(r.language, "en");
    assert!(!r.segments.is_empty(), "{r:?}");
    for s in &r.segments {
        assert!(
            s.start_s <= s.end_s && s.end_s <= r.audio_duration_s + 1e-6,
            "{s:?}"
        );
        for w in &s.words {
            assert!(w.start_s < w.end_s, "{w:?}");
            assert!((0.0..=1.0).contains(&w.probability), "{w:?}");
        }
    }
    assert!(r.segments.iter().any(|s| !s.words.is_empty()));
    let p = r.provenance.as_ref().expect("provenance");
    // `ot-engine/<runtime>`, the runtime as the catalog names it (wave-2 plan, "Provenance").
    assert_eq!(p.asr_provider, "ot-engine/native");
    assert_eq!(p.asr_model, "whisper-large-v3-turbo@fixture");
    let t = r.stage_timings.as_ref().expect("timings");
    for stage in ["decode", "vad", "asr"] {
        assert!(t.seconds.contains_key(stage), "{stage} in {t:?}");
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_whisper_job_runs_on_the_native_backend() {
    let f = engine().await;
    let r = result(&f.engine, whisper(&f.audio, false)).await;
    assert_transcript(&r);
    assert!(r.diarize_records.is_empty());
    let p = r.provenance.as_ref().expect("provenance");
    assert!(p.diarization_provider.is_empty(), "{p:?}");
    assert_eq!(p.asr_routing_reason, "user_choice", "{p:?}");
    assert_eq!(
        p.asr_task(),
        pb::AsrTask::Transcribe,
        "the result echoes the task that ran"
    );
    let t = r.stage_timings.as_ref().expect("timings");
    assert!(!t.seconds.contains_key("diarization"), "{t:?}");
    f.engine.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn the_combined_job_returns_the_transcript_beside_the_diarization() {
    let f = engine().await;
    let r = result(&f.engine, whisper(&f.audio, true)).await;
    assert_transcript(&r);
    assert!(!r.diarize_records.is_empty(), "{r:?}");
    let p = r.provenance.as_ref().expect("provenance");
    assert_eq!(p.diarization_provider, "ot-engine/speakrs");
    let t = r.stage_timings.as_ref().expect("timings");
    assert!(t.seconds.contains_key("diarization"), "{t:?}");
    f.engine.stop().await;
}

fn assigned(mut req: pb::SubmitRequest) -> pb::SubmitRequest {
    req.assembly = Some(pb::AssemblyOptions {
        mode: pb::AssemblyMode::Assigned.into(),
        ..Default::default()
    });
    req.required_features.push("jobs.assembly.assigned".into());
    req
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn an_assigned_job_without_diarization_puts_everything_on_the_solo_speaker() {
    let f = engine().await;
    let r = result(&f.engine, assigned(whisper(&f.audio, false))).await;
    assert!(
        r.segments.is_empty(),
        "the assigned transcript replaces them: {r:?}"
    );
    assert!(!r.assigned_segments.is_empty(), "{r:?}");
    for s in &r.assigned_segments {
        assert_eq!(s.speaker, "SPEAKER_00", "{s:?}");
        assert!(s.words.iter().all(|w| w.speaker == "SPEAKER_00"), "{s:?}");
    }
    f.engine.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn an_assigned_job_gives_each_word_a_speaker_of_the_diarization() {
    let f = engine().await;
    let r = result(&f.engine, assigned(whisper(&f.audio, true))).await;
    assert!(!r.assigned_segments.is_empty(), "{r:?}");
    assert!(!r.diarize_records.is_empty(), "{r:?}");
    for s in &r.assigned_segments {
        assert!(
            r.diarize_records.iter().any(|d| d.speaker == s.speaker),
            "{s:?} speaks as a speaker of the diarization"
        );
        assert!(s.words.iter().all(|w| !w.speaker.is_empty()), "{s:?}");
    }
    f.engine.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn the_combined_job_answers_request_gender_beside_the_transcript() {
    let model = Arc::new(CountingGender::default());
    let f = engine_with_gender(Some(model.clone())).await;
    let mut req = whisper(&f.audio, true);
    req.diarization
        .as_mut()
        .expect("diarization options")
        .request_gender = true;
    req.required_features.push("jobs.gender".into());
    let r = result(&f.engine, req).await;
    assert_transcript(&r);
    assert!(!r.speaker_gender.is_empty(), "{r:?}");
    for (label, g) in &r.speaker_gender {
        assert!(
            r.diarize_records.iter().any(|d| &d.speaker == label),
            "{label} is a speaker of the records"
        );
        assert_eq!(g.label, "male", "{g:?}");
    }
    assert!(model.calls() > 0);

    let calls = model.calls();
    let r = result(&f.engine, whisper(&f.audio, true)).await;
    assert!(r.speaker_gender.is_empty(), "{r:?}");
    assert_eq!(model.calls(), calls, "not asked, not run");
    f.engine.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_job_without_a_language_is_decoded_in_the_detected_one() {
    let f = engine().await;
    let mut req = whisper(&f.audio, false);
    if let Some(asr) = req.asr.as_mut() {
        asr.language.clear();
    }
    let r = result(&f.engine, req).await;
    assert!(
        ["en", "de", "fr", "es"].contains(&r.language.as_str()),
        "{}",
        r.language
    );
    assert!(!r.segments.is_empty());
    f.engine.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_family_this_engine_does_not_serve_is_rerouted_or_refused_as_asked() {
    let f = engine().await;
    let mut rerouted = whisper(&f.audio, false);
    let mut refused = whisper(&f.audio, false);
    for (req, policy) in [
        (&mut rerouted, pb::OnUnsupported::Reroute),
        (&mut refused, pb::OnUnsupported::Fail),
    ] {
        let asr = req.asr.as_mut().expect("asr");
        asr.family = pb::AsrFamily::Parakeet.into();
        asr.model = "parakeet-tdt-0_6b-v3".into();
        asr.on_unsupported = policy.into();
    }
    let r = result(&f.engine, rerouted).await;
    assert_transcript(&r);
    let reason = &r
        .provenance
        .as_ref()
        .expect("provenance")
        .asr_routing_reason;
    assert!(
        reason.contains("parakeet-tdt-0_6b-v3") && reason.contains("whisper-large-v3-turbo"),
        "{reason}"
    );
    match outcome(&f.engine, refused).await {
        pb::job_event::Kind::Error(e) => {
            assert_eq!(e.code(), pb::ErrorCode::FailedPrecondition, "{e:?}");
        }
        other => panic!("expected a refusal, got {other:?}"),
    }
    f.engine.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn capacity_advertises_recognition_and_both_assembly_modes() {
    let f = engine().await;
    let mut a = pb::admin_service_client::AdminServiceClient::with_interceptor(
        f.engine.channel().await,
        Bearer(SECRET),
    );
    let reply = a
        .capacity(pb::CapacityRequest {})
        .await
        .expect("capacity")
        .into_inner();
    for feature in [
        "jobs.asr",
        "jobs.assembly",
        "jobs.assembly.assigned",
        "jobs.diarize",
    ] {
        assert!(
            reply.features.iter().any(|x| x == feature),
            "{feature} in {:?}",
            reply.features
        );
    }
    assert!(
        reply
            .loaded_models
            .iter()
            .any(|m| m == "whisper-large-v3-turbo")
    );
    f.engine.stop().await;
}

fn words(r: &pb::JobResult) -> Vec<(String, f64, f64)> {
    r.segments
        .iter()
        .flat_map(|s| s.words.iter().map(|w| (w.word.clone(), w.start_s, w.end_s)))
        .collect()
}

/// Lane RF-AL: a job that lists the transcript's language gets its words re-timed by the
/// aligner (the tiny CTC fixture on the host reference: its times mean nothing, the contract
/// does), stamped in the provenance and timed as `align`; a job that does not, or lists another
/// language, keeps Whisper's times.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn listed_languages_are_retimed_by_the_aligner_and_others_keep_whisper_times() {
    let ctc = repo().join("engine/crates/ot-encoder/tests/fixtures/tiny-wav2vec2/w2v-ctc");
    let f = engine_with(None, Some(ctc)).await;
    let plain = result(&f.engine, whisper(&f.audio, false)).await;
    assert_transcript(&plain);
    let p = plain.provenance.as_ref().expect("provenance");
    assert!(p.word_timing.is_empty(), "{p:?}");
    let t = plain.stage_timings.as_ref().expect("timings");
    assert!(!t.seconds.contains_key("align"), "{t:?}");

    let ask = |languages: &[&str]| {
        let mut req = whisper(&f.audio, false);
        req.asr.as_mut().expect("asr options").align_languages =
            languages.iter().map(|l| (*l).to_owned()).collect();
        req.required_features.push("jobs.align".into());
        req
    };
    let other = result(&f.engine, ask(&["de"])).await;
    assert_eq!(
        words(&other),
        words(&plain),
        "an unlisted language was re-timed"
    );

    let aligned = result(&f.engine, ask(&["en"])).await;
    assert_transcript(&aligned);
    let p = aligned.provenance.as_ref().expect("provenance");
    assert_eq!(p.word_timing, "ctc-align:fixture");
    let t = aligned.stage_timings.as_ref().expect("timings");
    assert!(t.seconds.contains_key("align"), "{t:?}");
    let (before, after) = (words(&plain), words(&aligned));
    assert_eq!(
        before.iter().map(|w| &w.0).collect::<Vec<_>>(),
        after.iter().map(|w| &w.0).collect::<Vec<_>>(),
        "alignment changed the text"
    );
    assert_ne!(before, after, "no word was re-timed");
    for (seg, s) in aligned.segments.iter().zip(&plain.segments) {
        for w in &seg.words {
            assert!(
                w.start_s >= s.start_s - 1e-9 && w.end_s <= s.end_s + 1e-9,
                "{w:?} left its segment {s:?}"
            );
        }
    }
    f.engine.stop().await;
}

/// Lane ALN-E: `MediaService.Align` decodes only the span of a scratch WAV and re-times the text
/// with the alignment model the jobs share (the tiny CTC fixture on the host reference: its times
/// mean nothing, the contract does). The words are the text's tokens, in order, inside the span,
/// on the recording's timeline, stamped with the model.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn align_retimes_one_span_of_a_scratch_wav_on_the_recordings_timeline() {
    let ctc = repo().join("engine/crates/ot-encoder/tests/fixtures/tiny-wav2vec2/w2v-ctc");
    let f = engine_serving(None, Some(ctc), true).await;
    let mut media = pb::media_service_client::MediaServiceClient::with_interceptor(
        f.engine.channel().await,
        Bearer(SECRET),
    );
    let request = |language: &str, start_s: f64, end_s: f64| pb::AlignRequest {
        source: Some(pb::Source {
            location: Some(pb::source::Location::ScratchPath(f.audio.clone())),
        }),
        span: Some(pb::TimeSpan { start_s, end_s }),
        text: "hello again world".into(),
        language: language.into(),
        priority: pb::Priority::Interactive.into(),
        required_features: vec!["media.align".into()],
        ..pb::AlignRequest::default()
    };
    let reply = media
        .align(request("en", 2.0, 6.0))
        .await
        .expect("align")
        .into_inner();
    let spoken: Vec<&str> = reply.words.iter().map(|w| w.word.as_str()).collect();
    assert_eq!(spoken, ["hello", "again", "world"]);
    let mut at = 2.0;
    for w in &reply.words {
        assert!(
            w.start_s < w.end_s && w.start_s >= at - 1e-9 && w.end_s <= 6.0 + 1e-9,
            "{w:?}"
        );
        at = w.start_s;
    }
    assert_eq!(
        reply.provenance.expect("provenance").word_timing,
        "ctc-align:fixture"
    );

    let refused = |e: tonic::Status| (e.code(), e.message().to_owned());
    let no_model = media
        .align(request("de", 2.0, 6.0))
        .await
        .expect_err("no model");
    assert_eq!(refused(no_model).0, tonic::Code::FailedPrecondition);
    let bad_span = media
        .align(request("en", 6.0, 2.0))
        .await
        .expect_err("bad span");
    assert_eq!(refused(bad_span).0, tonic::Code::InvalidArgument);
    f.engine.stop().await;
}

/// An engine with no alignment model does not advertise `media.align` and refuses a request that
/// requires it, before reading any audio.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn without_an_alignment_model_media_align_is_not_advertised() {
    let f = engine_serving(None, None, true).await;
    let mut admin = pb::admin_service_client::AdminServiceClient::with_interceptor(
        f.engine.channel().await,
        Bearer(SECRET),
    );
    let features = admin
        .capacity(pb::CapacityRequest {})
        .await
        .expect("capacity")
        .into_inner()
        .features;
    assert!(!features.iter().any(|x| x == "media.align"), "{features:?}");
    assert!(features.iter().any(|x| x == "media.probe"), "{features:?}");
    let mut media = pb::media_service_client::MediaServiceClient::with_interceptor(
        f.engine.channel().await,
        Bearer(SECRET),
    );
    let error = media
        .align(pb::AlignRequest {
            required_features: vec!["media.align".into()],
            ..pb::AlignRequest::default()
        })
        .await
        .expect_err("not served");
    assert_eq!(error.code(), tonic::Code::FailedPrecondition);
    f.engine.stop().await;
}
