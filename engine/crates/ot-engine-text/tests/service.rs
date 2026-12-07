//! `TextService` on the fake backends: bounds, roles (all-in-one and a single role), model ids,
//! class queues, and the checks on what a backend returns.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

use std::collections::BTreeSet;
use std::num::NonZeroUsize;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use ot_engine_config::TextRole;
use ot_engine_core::{Class, EngineError, FairnessKey, Readiness, RejectReason};
use ot_engine_text::fake::{self, FakeClassifier, Gate};
use ot_engine_text::{
    Admit, AudioBacklog, Backends, CodePointRange, Embedder, EmbedderInfo, Embeddings, LaneConfig,
    ModelInfo, NerOptions, Role, RoleSelection, TextError, TextService,
};

const CFG: LaneConfig = LaneConfig {
    queue_size: 4,
    workers: 1,
    backfill_min_share: 0.05,
    backfill_max_running: None,
};

fn ready() -> Readiness {
    let r = Readiness::new();
    r.set_ready();
    r
}

fn start(backends: Backends, roles: &[TextRole]) -> TextService {
    TextService::start(backends, &RoleSelection::from_config(roles), CFG, ready()).unwrap()
}

const BULK: Admit = Admit {
    class: Class::Bulk,
    key: FairnessKey([0; 16]),
};

fn texts(v: &[&str]) -> Vec<String> {
    v.iter().map(|s| (*s).to_owned()).collect()
}

#[tokio::test]
async fn all_serves_every_capability_in_one_process() {
    let s = start(fake::all(), &[TextRole::All]);
    assert_eq!(s.roles(), Role::ALL.into_iter().collect::<BTreeSet<_>>());
    assert_eq!(
        s.features(),
        [
            "text.classify",
            "text.rerank",
            "text.embed",
            "text.ner",
            "text.pii",
            "text.sentences",
            "text.lexical"
        ]
    );

    let c = s
        .classify(BULK, "fake/toxic", texts(&["ok", "no!!"]))
        .await
        .unwrap();
    assert_eq!(c.revision, "rev-fake/toxic");
    assert!((c.items[1]["toxic"] - 0.5).abs() < 1e-12);

    let r = s
        .rerank(BULK, "fake/rerank", "a b".into(), texts(&["a", "a b", "c"]))
        .await
        .unwrap();
    assert_eq!(r.items, [1.0, 2.0, 0.0]);

    let e = s
        .embed(BULK, "fake/embed", texts(&["Zoë 東京"]))
        .await
        .unwrap();
    assert_eq!(e.items.vectors, [vec![6.0, 3.0, 3.0, 1.0]]);
    assert_eq!(e.items.prompt_tokens, 2);

    let n = s
        .ner(
            BULK,
            "fake/ner",
            texts(&["東京 to Zoë"]),
            NerOptions {
                labels: texts(&["Zoë"]),
                threshold: 0.5,
                flat_ner: true,
                multi_label: false,
            },
        )
        .await
        .unwrap();
    // Code points: "東京 to " is 6 code points (10 bytes).
    assert_eq!((n.items[0][0].start, n.items[0][0].end), (6, 9));

    let p = s
        .detect_pii(BULK, texts(&["mail é@x.io now"]), "en".into(), None)
        .await
        .unwrap();
    assert_eq!(p.revision, "fake-pii-1");
    assert_eq!((p.items[0][0].start, p.items[0][0].end), (5, 11));

    let t = s
        .sentences(BULK, texts(&["Zoë left. 東京 stayed."]), "en".into())
        .await
        .unwrap();
    assert_eq!(
        t.items[0],
        [
            CodePointRange { start: 0, end: 9 },
            CodePointRange { start: 10, end: 20 }
        ]
    );
}

#[tokio::test]
async fn an_embed_only_role_serves_embeddings_and_refuses_the_rest() {
    let s = start(fake::all(), &[TextRole::Embed]);
    assert_eq!(s.features(), ["text.embed"]);
    assert_eq!(s.loaded_models(), ["fake/embed"]);

    assert!(s.embed(BULK, "fake/embed", texts(&["a"])).await.is_ok());
    let e = s
        .classify(BULK, "fake/toxic", texts(&["a"]))
        .await
        .unwrap_err();
    assert_eq!(e, TextError::RoleNotServed(Role::Classify));
    let e = s
        .detect_pii(BULK, texts(&["a"]), "en".into(), None)
        .await
        .unwrap_err();
    assert_eq!(e, TextError::RoleNotServed(Role::Pii));
}

#[tokio::test]
async fn a_pii_role_keeps_the_span_model_it_uses_for_use_ner() {
    let s = start(fake::all(), &[TextRole::Pii]);
    assert_eq!(s.features(), ["text.pii"]);
    let p = s
        .detect_pii(BULK, texts(&["Ana saw Ana"]), "en".into(), Some("fake/ner"))
        .await;
    // The fake NER looks for the label "person", absent here: the call works, no PERSON span.
    assert_eq!(p.unwrap().items, [vec![]]);
    let e = s
        .ner(
            BULK,
            "fake/ner",
            texts(&["a"]),
            NerOptions {
                labels: texts(&["x"]),
                threshold: 0.5,
                flat_ner: true,
                multi_label: false,
            },
        )
        .await
        .unwrap_err();
    assert_eq!(e, TextError::RoleNotServed(Role::Ner));
}

#[tokio::test]
async fn a_named_role_without_a_backend_does_not_start() {
    let backends = Backends {
        embedders: fake::all().embedders,
        ..Backends::default()
    };
    let e = TextService::start(
        backends,
        &RoleSelection::from_config(&[TextRole::Embed, TextRole::Rerank]),
        CFG,
        ready(),
    )
    .err()
    .unwrap();
    assert_eq!(e.0, [Role::Rerank].into_iter().collect());
}

#[tokio::test]
async fn sixty_five_texts_are_refused_before_the_backend_runs() {
    let s = start(fake::all(), &[TextRole::All]);
    let e = s
        .classify(BULK, "fake/toxic", vec!["a".into(); 65])
        .await
        .unwrap_err();
    assert!(
        matches!(e, TextError::Engine(EngineError::InvalidArgument(_))),
        "{e:?}"
    );
    assert!(
        s.classify(BULK, "fake/toxic", vec!["a".into(); 64])
            .await
            .is_ok()
    );
    let e = s
        .rerank(BULK, "fake/rerank", "q".into(), vec!["p".into(); 65])
        .await
        .unwrap_err();
    assert!(matches!(
        e,
        TextError::Engine(EngineError::InvalidArgument(_))
    ));
}

#[tokio::test]
async fn an_unknown_or_missing_model_id_is_refused() {
    let s = start(fake::all(), &[TextRole::All]);
    let e = s
        .embed(BULK, "other/model", texts(&["a"]))
        .await
        .unwrap_err();
    assert_eq!(
        e,
        TextError::ModelNotServed {
            role: Role::Embed,
            model: "other/model".into()
        }
    );
    let e = s.embed(BULK, "", texts(&["a"])).await.unwrap_err();
    assert!(matches!(
        e,
        TextError::Engine(EngineError::InvalidArgument(_))
    ));
}

#[tokio::test]
async fn a_not_ready_engine_answers_unavailable() {
    let s = TextService::start(fake::all(), &RoleSelection::All, CFG, Readiness::new()).unwrap();
    let e = s
        .embed(BULK, "fake/embed", texts(&["a"]))
        .await
        .unwrap_err();
    assert!(matches!(e, TextError::Engine(EngineError::Unavailable(_))));
}

#[tokio::test]
async fn a_full_class_queue_is_resource_exhausted_with_a_retry_hint() {
    let gate = Gate::closed();
    let backends = Backends {
        classifiers: vec![Arc::new(FakeClassifier::gated("g", Arc::clone(&gate)))],
        ..Backends::default()
    };
    let s = Arc::new(start(backends, &[TextRole::All]));
    // One call runs (one worker), queue_size more wait in the bulk class.
    let mut held = Vec::new();
    for _ in 0..=CFG.queue_size {
        let s = Arc::clone(&s);
        held.push(tokio::spawn(async move {
            s.classify(BULK, "g", vec!["a".into()]).await
        }));
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert_eq!(s.queue_depth(Role::Classify, Class::Bulk), CFG.queue_size);
    let e = s.classify(BULK, "g", vec!["a".into()]).await.unwrap_err();
    match e {
        TextError::Engine(EngineError::ResourceExhausted {
            reason,
            retry_after,
        }) => {
            assert_eq!(reason, RejectReason::QueueFull);
            assert!(retry_after >= Duration::from_millis(250));
        }
        other => panic!("expected RESOURCE_EXHAUSTED, got {other:?}"),
    }
    // The interactive class has its own bound: a waiting user is not refused because bulk is full.
    let s2 = Arc::clone(&s);
    let interactive = tokio::spawn(async move {
        let admit = Admit {
            class: Class::Interactive,
            key: FairnessKey::default(),
        };
        s2.classify(admit, "g", vec!["a".into()]).await
    });
    gate.open();
    for h in held {
        assert!(h.await.unwrap().is_ok());
    }
    assert!(interactive.await.unwrap().is_ok());
}

/// An embedder that reports byte offsets' worth of width: returns a wrong-width vector.
struct WrongWidth(ModelInfo, EmbedderInfo);

impl Embedder for WrongWidth {
    fn model(&self) -> &ModelInfo {
        &self.0
    }
    fn info(&self) -> &EmbedderInfo {
        &self.1
    }
    fn embed(&self, _class: Class, texts: &[String]) -> Result<Embeddings, EngineError> {
        Ok(Embeddings {
            vectors: vec![vec![0.0; 3]; texts.len()],
            prompt_tokens: 0,
        })
    }
}

#[tokio::test]
async fn a_backend_reply_of_the_wrong_shape_is_internal() {
    let backends = Backends {
        embedders: vec![Arc::new(WrongWidth(
            ModelInfo {
                id: "w".into(),
                revision: "r".into(),
            },
            EmbedderInfo {
                dimension: 4,
                max_input_tokens: 8,
                dtype: "float32".into(),
            },
        ))],
        ..Backends::default()
    };
    let s = start(backends, &[TextRole::All]);
    let e = s.embed(BULK, "w", texts(&["a"])).await.unwrap_err();
    assert!(
        matches!(e, TextError::Engine(EngineError::Internal(_))),
        "{e:?}"
    );
}

/// Opens the gate when dropped, so a failing assertion ends the test instead of leaving a
/// blocking-pool thread held at the gate (the runtime waits for those on shutdown).
struct OpenOnDrop(Arc<Gate>);

impl Drop for OpenOnDrop {
    fn drop(&mut self) {
        self.0.open();
    }
}

/// Audio work in flight while the flag is set.
struct Busy(AtomicBool);

impl AudioBacklog for Busy {
    fn audio_busy(&self) -> bool {
        self.0.load(Ordering::SeqCst)
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn backfill_yields_to_interactive_while_audio_work_is_queued() {
    // Two workers; a backfill model held at a gate and a fast interactive one, on one role.
    let gate = Gate::closed();
    let _release = OpenOnDrop(Arc::clone(&gate));
    let backends = Backends {
        classifiers: vec![
            Arc::new(FakeClassifier::gated("slow", Arc::clone(&gate))),
            Arc::new(FakeClassifier::new("fast")),
        ],
        ..Backends::default()
    };
    let busy = Arc::new(Busy(AtomicBool::new(true)));
    let cfg = LaneConfig { workers: 2, ..CFG };
    let s = Arc::new(
        TextService::start_with(
            backends,
            &RoleSelection::All,
            cfg,
            ready(),
            Arc::clone(&busy) as Arc<dyn AudioBacklog>,
        )
        .unwrap(),
    );
    let backfill = Admit {
        class: Class::Backfill,
        key: FairnessKey::default(),
    };
    let call = |admit: Admit, model: &'static str| {
        let s = Arc::clone(&s);
        tokio::spawn(async move { s.classify(admit, model, vec!["a".into()]).await })
    };
    let first = call(backfill, "slow");
    tokio::time::sleep(Duration::from_millis(100)).await;
    // While audio is busy a second backfill call does not take the free worker ...
    let second = call(backfill, "slow");
    tokio::time::sleep(Duration::from_millis(100)).await;
    assert_eq!(s.queue_depth(Role::Classify, Class::Backfill), 1);
    // ... so an interactive call that arrives later runs at once.
    let interactive = Admit {
        class: Class::Interactive,
        key: FairnessKey::default(),
    };
    let answered = tokio::time::timeout(Duration::from_secs(2), call(interactive, "fast")).await;
    assert!(matches!(answered, Ok(Ok(Ok(_)))), "{answered:?}");
    assert_eq!(s.queue_depth(Role::Classify, Class::Backfill), 1);
    // Once the audio work is done the held backfill call starts.
    busy.0.store(false, Ordering::SeqCst);
    tokio::time::sleep(Duration::from_millis(200)).await;
    assert_eq!(s.queue_depth(Role::Classify, Class::Backfill), 0);
    gate.open();
    assert!(first.await.unwrap().is_ok());
    assert!(second.await.unwrap().is_ok());
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn the_desktop_backfill_cap_holds_a_second_call_with_no_audio_work() {
    // Two free workers and no audio work: without a cap both backfill calls would run.
    let gate = Gate::closed();
    let _release = OpenOnDrop(Arc::clone(&gate));
    let backends = Backends {
        classifiers: vec![Arc::new(FakeClassifier::gated("slow", Arc::clone(&gate)))],
        ..Backends::default()
    };
    let idle = Arc::new(Busy(AtomicBool::new(false)));
    let cfg = LaneConfig {
        workers: 2,
        backfill_max_running: NonZeroUsize::new(1),
        ..CFG
    };
    let s = Arc::new(
        TextService::start_with(
            backends,
            &RoleSelection::All,
            cfg,
            ready(),
            idle as Arc<dyn AudioBacklog>,
        )
        .unwrap(),
    );
    let backfill = Admit {
        class: Class::Backfill,
        key: FairnessKey::default(),
    };
    let call = || {
        let s = Arc::clone(&s);
        tokio::spawn(async move { s.classify(backfill, "slow", vec!["a".into()]).await })
    };
    let first = call();
    tokio::time::sleep(Duration::from_millis(100)).await;
    let second = call();
    tokio::time::sleep(Duration::from_millis(200)).await;
    assert_eq!(
        s.queue_depth(Role::Classify, Class::Backfill),
        1,
        "the second backfill call waits for the first"
    );
    gate.open();
    assert!(first.await.unwrap().is_ok());
    assert!(second.await.unwrap().is_ok());
}
