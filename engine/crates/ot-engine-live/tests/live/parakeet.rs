//! `ParakeetDecoder` over the engine's ASR backend trait, on `ot-engine-asr`'s fake backend
//! (dressed as a Parakeet model): windows go in as jobs, words and segment ends come out.

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use ot_engine_asr::testing::{FakeBackend, fake_descriptor, word_per_second};
use ot_engine_asr::{
    AsrBackend, AsrCapabilities, AsrError, AsrOptions, Family, LanguageSet, ModelDescriptor,
    ModelHold, PcmSource, Submission, WindowPlanner,
};
use ot_engine_core::JobCtx;
use ot_engine_live::asr::decoder::{DecodeRequest, FamilyDecoder};
use ot_engine_live::asr::parakeet::ParakeetDecoder;

use crate::common::live_jobs;

struct AsParakeet {
    inner: FakeBackend,
    descriptor: ModelDescriptor,
    /// Holds on the model alive now.
    held: Arc<AtomicU64>,
}

/// One hold on [`AsParakeet`]'s model, counted while it lives.
struct Held(Arc<AtomicU64>);

impl Drop for Held {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

impl AsrBackend for AsParakeet {
    fn descriptor(&self) -> &ModelDescriptor {
        &self.descriptor
    }
    fn capabilities(&self) -> &AsrCapabilities {
        self.inner.capabilities()
    }
    fn planner(&self, opts: &AsrOptions) -> Box<dyn WindowPlanner> {
        self.inner.planner(opts)
    }
    fn keep(&self) {
        self.inner.keep();
    }
    fn hold(&self) -> Result<Option<ModelHold>, AsrError> {
        self.held.fetch_add(1, Ordering::SeqCst);
        Ok(Some(Box::new(Held(Arc::clone(&self.held)))))
    }
    fn submit(
        &self,
        ctx: &JobCtx,
        pcm: PcmSource<'_>,
        opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError> {
        self.inner.submit(ctx, pcm, opts, work)
    }
}

fn backend(family: Family) -> Arc<AsParakeet> {
    let descriptor = ModelDescriptor {
        family,
        languages: LanguageSet::Codes(vec!["en".into(), "de".into()]),
        ..fake_descriptor()
    };
    Arc::new(AsParakeet {
        inner: FakeBackend::new(Arc::new(word_per_second), 8, Duration::ZERO),
        descriptor,
        held: Arc::default(),
    })
}

#[test]
fn a_batch_of_windows_comes_back_as_trimmed_words_and_segment_ends() {
    let decoder = ParakeetDecoder::new(backend(Family::Parakeet), live_jobs(), 4).unwrap();
    let a = vec![0_i16; 56_000];
    let b = vec![0_i16; 32_000];
    let batch = [
        DecodeRequest {
            session_uuid: "a",
            language: "en",
            samples: &a,
            prompt: "ignored",
            voiced_s: 3.5,
            alignatt: None,
        },
        DecodeRequest {
            session_uuid: "b",
            language: "de-AT",
            samples: &b,
            prompt: "",
            voiced_s: 2.0,
            alignatt: None,
        },
    ];
    let out = decoder.decode(&batch);
    let first = out[0].as_ref().unwrap();
    let texts: Vec<&str> = first.words.iter().map(|w| w.text.as_str()).collect();
    assert_eq!(texts.len(), 3, "one word per whole second of 3.5 s");
    assert!(texts.iter().all(|t| t.starts_with('w') && !t.contains(' ')));
    assert_eq!(first.segment_ends.len(), 1);
    assert_eq!(out[1].as_ref().unwrap().words.len(), 2);
}

/// A live session's hold on the decoder is a hold on the backend's model.
#[test]
fn the_decoder_holds_the_backend_model() {
    let backend = backend(Family::Parakeet);
    let decoder = ParakeetDecoder::new(Arc::clone(&backend) as _, live_jobs(), 4).unwrap();
    let hold = decoder.hold().unwrap();
    assert!(hold.is_some());
    assert_eq!(backend.held.load(Ordering::SeqCst), 1);
    drop(hold);
    assert_eq!(backend.held.load(Ordering::SeqCst), 0);
}

/// On a Parakeet deployment the token names the chosen Parakeet model (`pm`: its id, or empty for
/// the engine's default): a session that names this one has the card keep it; one that names
/// none, or another model, does not.
#[test]
fn a_session_naming_this_parakeet_model_keeps_it() {
    let backend = backend(Family::Parakeet);
    let decoder = ParakeetDecoder::new(Arc::clone(&backend) as _, live_jobs(), 4).unwrap();
    let id = decoder.model().to_owned();
    drop(decoder.open_session("none", None).unwrap());
    drop(
        decoder
            .open_session("other", Some("parakeet-tdt-0_6b-v2-other"))
            .unwrap(),
    );
    assert_eq!(backend.inner.kept(), 0);
    drop(decoder.open_session("default", Some("")).unwrap());
    drop(decoder.open_session("named", Some(&id)).unwrap());
    assert_eq!(backend.inner.kept(), 2);
}

#[test]
fn only_a_parakeet_model_is_accepted_and_its_languages_are_the_models() {
    assert!(ParakeetDecoder::new(backend(Family::Whisper), live_jobs(), 4).is_err());
    let decoder = ParakeetDecoder::new(backend(Family::Parakeet), live_jobs(), 4).unwrap();
    let cover = decoder.languages();
    assert!(cover.covers("de-AT") && !cover.covers("ja") && !cover.covers("auto"));
}
