//! `WhisperDecoder` over the engine's ASR backend trait, on `ot-engine-asr`'s fake backend (a
//! Whisper model): the options each window's job carries (language, prompt), the language lock
//! per session, and how a batch maps back to its windows.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use ot_engine_asr::testing::{FakeBackend, fake_descriptor, job_ctx_for, word_per_second};
use ot_engine_asr::{
    AlignAttRequest, AsrBackend, AsrCapabilities, AsrError, AsrOptions, Family, LanguageIdentifier,
    LanguageScore, ModelDescriptor, PcmSource, Submission, WindowPlanner, WindowSpec,
};
use ot_engine_core::{Class, FairnessKey, JobCtx};
use ot_engine_live::asr::backend_windows::JobSource;
use ot_engine_live::asr::decoder::{DecodeRequest, FamilyDecoder};
use ot_engine_live::asr::whisper::{LanguageLock, MAX_PROMPT_CHARS, WhisperDecoder};
use ot_engine_live::error::LiveError;
use tokio_util::sync::CancellationToken;

/// The fake backend, remembering the options of every job it was given.
struct Recording {
    inner: FakeBackend,
    descriptor: ModelDescriptor,
    seen: Mutex<Vec<AsrOptions>>,
}

impl AsrBackend for Recording {
    fn descriptor(&self) -> &ModelDescriptor {
        &self.descriptor
    }
    fn capabilities(&self) -> &AsrCapabilities {
        self.inner.capabilities()
    }
    fn planner(&self, opts: &AsrOptions) -> Box<dyn WindowPlanner> {
        self.inner.planner(opts)
    }
    fn submit(
        &self,
        ctx: &JobCtx,
        pcm: PcmSource<'_>,
        opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError> {
        self.seen.lock().unwrap().push(opts.clone());
        self.inner.submit(ctx, pcm, opts, work)
    }
}

/// Answers a fixed language and counts the windows it was asked about (their sample counts).
#[derive(Default)]
struct Identifier {
    asked: Mutex<Vec<u64>>,
    fail: Mutex<bool>,
}

impl LanguageIdentifier for Identifier {
    fn detect(
        &self,
        _ctx: &JobCtx,
        pcm: PcmSource<'_>,
        probes: &[WindowSpec],
    ) -> Result<Vec<Vec<LanguageScore>>, AsrError> {
        let PcmSource::Host(p) = pcm else {
            panic!("a host spool")
        };
        assert_eq!(probes.len(), 1, "the window is one probe");
        assert_eq!(probes[0].samples(), p.watermark(), "the whole window");
        if *self.fail.lock().unwrap() {
            return Err(AsrError::Backend("the model is busy".into()));
        }
        self.asked.lock().unwrap().push(p.watermark());
        Ok(vec![vec![LanguageScore {
            code: "de".into(),
            probability: 0.9,
        }]])
    }
}

struct Rig {
    decoder: WhisperDecoder,
    backend: Arc<Recording>,
    identifier: Arc<Identifier>,
}

fn rig_of(family: Family) -> Result<Rig, LiveError> {
    let backend = Arc::new(Recording {
        inner: FakeBackend::new(Arc::new(word_per_second), 8, Duration::ZERO),
        descriptor: ModelDescriptor {
            family,
            ..fake_descriptor()
        },
        seen: Mutex::default(),
    });
    let identifier = Arc::new(Identifier::default());
    let next = AtomicU64::new(1);
    let jobs: JobSource = Arc::new(move |_seconds| {
        let id = u128::from(next.fetch_add(1, Ordering::Relaxed));
        job_ctx_for(
            id,
            Class::Live,
            FairnessKey::default(),
            CancellationToken::new(),
        )
        .map(|(ctx, _permit)| ctx)
        .map_err(|e| LiveError::Failed(format!("{e:?}")))
    });
    let decoder = WhisperDecoder::new(
        Arc::clone(&backend) as Arc<dyn AsrBackend>,
        Arc::clone(&identifier) as Arc<dyn LanguageIdentifier>,
        jobs,
        4,
        LanguageLock::after_voiced(1.0),
    )?;
    Ok(Rig {
        decoder,
        backend,
        identifier,
    })
}

fn rig() -> Rig {
    rig_of(Family::Whisper).unwrap()
}

fn request<'a>(
    session: &'a str,
    language: &'a str,
    samples: &'a [i16],
    prompt: &'a str,
) -> DecodeRequest<'a> {
    DecodeRequest {
        session_uuid: session,
        language,
        samples,
        prompt,
        // The whole window is speech unless a test says otherwise.
        voiced_s: samples.len() as f64 / 16_000.0,
        alignatt: None,
    }
}

impl Rig {
    fn seen(&self) -> Vec<AsrOptions> {
        self.backend.seen.lock().unwrap().clone()
    }
    fn identified(&self) -> usize {
        self.identifier.asked.lock().unwrap().len()
    }
}

#[test]
fn only_a_whisper_model_is_accepted() {
    assert!(rig_of(Family::Parakeet).is_err());
}

#[test]
fn the_prompt_conditions_the_decode_and_never_exceeds_200_characters() {
    let r = rig();
    let audio = vec![0_i16; 16_000];
    let long: String = (0..60).map(|i| format!(" word{i:02}")).collect();
    assert!(long.chars().count() > MAX_PROMPT_CHARS);
    let wide = "é".repeat(MAX_PROMPT_CHARS + 50);
    r.decoder.decode(&[
        request("a", "en", &audio, ""),
        request("b", "en", &audio, " hello there"),
        request("c", "en", &audio, &long),
        request("d", "ja", &audio, &wide),
    ]);
    let mut seen = r.seen().into_iter().map(|o| o.initial_prompt).peekable();
    assert_eq!(seen.next().unwrap(), None, "no committed text, no prompt");
    assert_eq!(seen.next().unwrap().as_deref(), Some(" hello there"));
    let bounded = seen.next().unwrap().unwrap();
    assert_eq!(bounded.chars().count(), MAX_PROMPT_CHARS);
    assert!(long.ends_with(&bounded), "the newest text is kept");
    let bounded = seen.next().unwrap().unwrap();
    assert_eq!(bounded.chars().count(), MAX_PROMPT_CHARS);
}

#[test]
fn a_decode_skips_the_batch_vad_and_uses_whisper_streamings_beam() {
    let r = rig();
    r.decoder.decode(&[request("a", "en", &[0; 16_000], "")]);
    let o = &r.seen()[0];
    assert!(!o.vad.enabled, "the endpointer already chose the speech");
    assert_eq!(o.beam, 5, "whisper_streaming's beam");
    assert_eq!(o.language.as_deref(), Some("en"));
}

#[test]
fn an_alignatt_window_is_decoded_greedily_with_its_state_and_no_text_prompt() {
    let r = rig();
    let state = AlignAttRequest {
        forced: vec![50, 51],
        last_attend_frame: 40,
        frame_threshold: 25,
        ..AlignAttRequest::default()
    };
    let audio = vec![0_i16; 16_000];
    let req = DecodeRequest {
        alignatt: Some(&state),
        ..request("a", "en", &audio, " committed text")
    };
    r.decoder.decode(&[req]);
    let o = &r.seen()[0];
    assert_eq!(o.beam, 1, "the reference's greedy decoder");
    assert_eq!(o.alignatt.as_ref(), Some(&state));
    assert_eq!(
        o.initial_prompt, None,
        "the policy conditions on its own context"
    );
    assert!(!o.vad.enabled);
}

#[test]
fn words_keep_their_leading_space_and_segment_ends_come_back() {
    let r = rig();
    assert_eq!(r.decoder.word_separator(), "");
    let out = r.decoder.decode(&[request("a", "en", &[0; 56_000], "")]);
    let d = out[0].as_ref().unwrap();
    assert_eq!(d.words.len(), 3, "one word per whole second of 3.5 s");
    assert!(d.words.iter().all(|w| w.text.starts_with(" w")));
    assert_eq!(d.segment_ends.len(), 1);
    assert!((d.segment_ends[0] - d.words[2].end).abs() < 1e-9);
}

#[test]
fn an_explicit_language_is_passed_by_its_primary_code_and_never_identified() {
    let r = rig();
    r.decoder.decode(&[request("a", "pt-BR", &[0; 16_000], "")]);
    assert_eq!(r.seen()[0].language.as_deref(), Some("pt"));
    assert_eq!(r.identified(), 0);
}

#[test]
fn an_auto_session_identifies_once_and_decodes_every_later_window_in_that_language() {
    let r = rig();
    let first = vec![0_i16; 32_000];
    let later = vec![0_i16; 48_000];
    r.decoder.decode(&[request("s1", "auto", &first, "")]);
    r.decoder.decode(&[request("s1", "auto", &later, "")]);
    r.decoder.decode(&[request("s1", "auto", &later, "")]);
    assert_eq!(
        *r.identifier.asked.lock().unwrap(),
        [32_000],
        "once, on the first window"
    );
    assert!(
        r.seen().iter().all(|o| o.language.as_deref() == Some("de")),
        "all three decode in the locked language"
    );
}

#[test]
fn a_first_window_with_too_little_speech_is_identified_but_locks_nothing() {
    let r = rig();
    let short = vec![0_i16; 4_800];
    r.decoder.decode(&[request("s1", "auto", &short, "")]);
    r.decoder.decode(&[request("s1", "auto", &short, "")]);
    assert_eq!(r.identified(), 2, "0.3 s of speech twice: identified twice");
    assert!(
        r.seen().iter().all(|o| o.language.as_deref() == Some("de")),
        "each window still decodes in the language it was identified as"
    );
    let enough = vec![0_i16; 32_000];
    r.decoder.decode(&[request("s1", "auto", &enough, "")]);
    r.decoder.decode(&[request("s1", "auto", &enough, "")]);
    assert_eq!(
        r.identified(),
        3,
        "the 2 s window locked it; the window after it did not identify"
    );
}

#[test]
fn the_lock_belongs_to_one_session_and_ends_with_it() {
    let r = rig();
    let audio = vec![0_i16; 16_000];
    r.decoder.decode(&[request("s1", "auto", &audio, "")]);
    r.decoder.decode(&[request("s2", "auto", &audio, "")]);
    assert_eq!(r.identified(), 2, "a second session identifies for itself");
    r.decoder.end_session("s1");
    r.decoder.decode(&[request("s1", "auto", &audio, "")]);
    r.decoder.decode(&[request("s2", "auto", &audio, "")]);
    assert_eq!(
        r.identified(),
        3,
        "s1 again after its lock ended; s2 still locked"
    );
}

#[test]
fn a_failed_identification_fails_its_window_only_and_locks_nothing() {
    let r = rig();
    let audio = vec![0_i16; 16_000];
    *r.identifier.fail.lock().unwrap() = true;
    let out = r.decoder.decode(&[
        request("s1", "auto", &audio, ""),
        request("s2", "en", &[0; 32_000], ""),
    ]);
    assert!(out[0].is_err());
    assert_eq!(
        out[1].as_ref().unwrap().words.len(),
        2,
        "the other window decodes"
    );
    *r.identifier.fail.lock().unwrap() = false;
    let out = r.decoder.decode(&[request("s1", "auto", &audio, "")]);
    assert!(out[0].is_ok(), "the next hop identifies again");
    assert_eq!(r.identified(), 1);
}

#[test]
fn a_batch_comes_back_in_order_one_answer_per_window() {
    let r = rig();
    let a = vec![0_i16; 16_000];
    let b = vec![0_i16; 48_000];
    let c = vec![0_i16; 32_000];
    let out = r.decoder.decode(&[
        request("a", "en", &a, ""),
        request("b", "de-AT", &b, ""),
        request("c", "auto", &c, ""),
    ]);
    let counts: Vec<usize> = out
        .iter()
        .map(|o| o.as_ref().unwrap().words.len())
        .collect();
    assert_eq!(counts, [1, 3, 2], "each answer is its own window's");
    let langs: Vec<_> = r.seen().into_iter().filter_map(|o| o.language).collect();
    assert_eq!(langs.len(), 3);
    assert!(langs.contains(&"en".to_owned()) && langs.contains(&"de".to_owned()));
    assert_eq!(r.decoder.max_batch(), 4);
}

/// A session decodes and identifies on the model it names (the token's `wm`, the deployment's
/// chosen offline model), holds that model, and reports it; a session that names none runs on
/// the decoder's own. Two sessions in one batch each run on their own model.
#[test]
fn a_session_runs_on_the_model_it_names_and_reports_it() {
    let slot = rig();
    let other = Arc::new(Recording {
        inner: FakeBackend::new(Arc::new(word_per_second), 8, Duration::ZERO),
        descriptor: ModelDescriptor {
            engine_id: "whisper-other".into(),
            ..fake_descriptor()
        },
        seen: Mutex::default(),
    });
    let other_lid = Arc::new(Identifier::default());
    let (b, l) = (Arc::clone(&slot.backend), Arc::clone(&slot.identifier));
    let (ob, ol) = (Arc::clone(&other), Arc::clone(&other_lid));
    let pick: ot_engine_live::asr::whisper::WhisperPick = Arc::new(
        move |name: Option<&str>| -> (Arc<dyn AsrBackend>, Arc<dyn LanguageIdentifier>) {
            if name == Some("whisper-other") {
                (ob.clone(), ol.clone())
            } else {
                (b.clone(), l.clone())
            }
        },
    );
    let next = AtomicU64::new(1);
    let jobs: JobSource = Arc::new(move |_seconds| {
        let id = u128::from(next.fetch_add(1, Ordering::Relaxed));
        job_ctx_for(
            id,
            Class::Live,
            FairnessKey::default(),
            CancellationToken::new(),
        )
        .map(|(ctx, _permit)| ctx)
        .map_err(|e| LiveError::Failed(format!("{e:?}")))
    });
    let decoder =
        WhisperDecoder::following(pick, jobs, 4, LanguageLock::after_voiced(1.0)).unwrap();
    let slot_id = fake_descriptor().engine_id;
    assert_eq!(
        decoder.session_model(Some("whisper-other")),
        "whisper-other"
    );
    assert_eq!(decoder.session_model(None), slot_id);
    drop(
        decoder
            .open_session("chosen", Some("whisper-other"))
            .unwrap(),
    );
    drop(decoder.open_session("plain", None).unwrap());
    let audio = vec![0_i16; 32_000];
    let out = decoder.decode(&[
        request("chosen", "auto", &audio, ""),
        request("plain", "en", &audio, ""),
    ]);
    assert!(out.iter().all(Result::is_ok), "{out:?}");
    assert_eq!(
        other.seen.lock().unwrap().len(),
        1,
        "the named model decoded its window"
    );
    assert_eq!(
        slot.seen().len(),
        1,
        "the session that named none ran on the decoder's own"
    );
    assert_eq!(
        other_lid.asked.lock().unwrap().len(),
        1,
        "identified on the named model"
    );
    assert_eq!(slot.identified(), 0);
}
