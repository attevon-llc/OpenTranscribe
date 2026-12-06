//! The span half of `native.rs`: GLiNER in the engine (lane RF-E4): the tiny GLiNER of `ot-encoder`'s fixtures as a span set
//! through `native::build`, on the host reference behind a counting placement.
//!
//! - concurrent `Ner` calls from many threads share one load and one span pass, and each gets
//!   exactly what the model gives its texts called directly;
//! - nothing loads before the first call, the weights lease is the FP32 footprint known
//!   before loading, and an idle model is unloaded and loads again on the next call.

use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::Duration;

use crate::common::World;
use ot_encoder::export::{ExportOptions, describe_encoder, export_encoder};
use ot_encoder::manifest::WeightDtype;
use ot_encoder::program::Precision;
use ot_encoder::reference::gliner::HostSpan;
use ot_engine_core::Class;
use ot_engine_gpu::{Governor, ModelId, ModelState};
use ot_engine_text::backend::{NerOptions, SpanNer, TextSpan};
use ot_engine_text::fake::tiny;
use ot_engine_text::gliner::GlinerModel;
use ot_engine_text::native::{NativeSets, build};
use ot_engine_text::{Role, RoleSelection};

fn options() -> NerOptions {
    NerOptions {
        labels: vec!["t10".into(), "t11".into(), "t12".into()],
        // The tiny model's scores sit around 0.5: a low threshold keeps spans in the replies.
        threshold: 0.2,
        flat_ner: true,
        multi_label: false,
    }
}

fn export(dir: &Path) -> ot_encoder::export::Exported {
    let info = tiny::info(tiny::GLINER);
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some(info.id),
        revision: Some(info.revision),
        license: "Apache-2.0".into(),
    };
    export_encoder(dir, &options).unwrap()
}

/// What GLiNER answers for `texts` with the model called on this thread, not through the pool.
fn direct(dir: &Path, texts: &[String]) -> Vec<Vec<TextSpan>> {
    let host = HostSpan::new(&export(dir)).unwrap();
    let model = GlinerModel::new(dir, tiny::info(tiny::GLINER), Box::new(host)).unwrap();
    model.ner(Class::Bulk, texts, &options()).unwrap()
}

/// The span NER `native::build` makes for the tiny GLiNER, evicted in `class`.
fn ner(w: &World, class: Class) -> Arc<dyn SpanNer> {
    let sets = NativeSets {
        ners: vec![tiny::gliner_spec(w.root.path(), class).unwrap()],
        ..NativeSets::default()
    };
    let (backends, skipped) = build(Some(&w.pool), &sets, &RoleSelection::All);
    assert!(skipped.is_empty(), "{skipped:?}");
    assert!(backends.roles().contains(&Role::Ner));
    assert_eq!(backends.ners.len(), 1, "one span NER");
    Arc::clone(&backends.ners[0])
}

/// One text per caller, each a different length: the calls must come back to their callers.
fn text(i: usize) -> String {
    (0..3 + i)
        .map(|k| format!("t{}", 20 + (i * 7 + k * 3) % 40))
        .collect::<Vec<_>>()
        .join(" ")
}

#[test]
fn concurrent_ner_calls_share_one_load_and_one_span_pass() {
    // The batcher waits up to 2 s for 8 calls to join; the 8 threads submit within it.
    let n = 8;
    let w = World::new(Duration::from_secs(2), u32::try_from(n).unwrap());
    let model = ner(&w, Class::Backfill);
    let id = ModelId::new(tiny::GLINER);
    assert_eq!(
        w.registry.state(&id),
        Some(ModelState::Absent),
        "lazy: nothing loads before the first call"
    );
    assert_eq!(w.governor.snapshot().leased_bytes(), 0);

    let replies: Vec<(usize, Vec<Vec<TextSpan>>)> = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..n)
            .map(|i| {
                let model = Arc::clone(&model);
                scope.spawn(move || {
                    let texts = vec![text(i), text(i + n)];
                    (
                        i,
                        model.ner(Class::Interactive, &texts, &options()).unwrap(),
                    )
                })
            })
            .collect();
        handles.into_iter().map(|h| h.join().unwrap()).collect()
    });

    let dir = tiny::gliner_set_dir(w.root.path()).unwrap();
    let mut spans = 0;
    for (i, got) in &replies {
        let want = direct(&dir, &[text(*i), text(*i + n)]);
        spans += want.iter().map(Vec::len).sum::<usize>();
        assert_eq!(
            got, &want,
            "caller {i} got another caller's rows or other scores"
        );
    }
    assert!(spans > 0, "the threshold leaves spans to compare");
    let p = &w.placement;
    assert_eq!(p.span_opens.load(Ordering::SeqCst), 1, "one load");
    assert_eq!(p.span_passes.load(Ordering::SeqCst), 1, "one span pass");
    assert_eq!(
        p.span_max_rows.load(Ordering::SeqCst),
        2 * n,
        "every call's rows"
    );
    assert_eq!(w.registry.state(&id), Some(ModelState::Ready));

    // The weights lease: the FP32 footprint (the host's span workspace is RAM, 0).
    let info = tiny::info(tiny::GLINER);
    let manifest = describe_encoder(
        &dir,
        &ExportOptions {
            dtype: WeightDtype::F32,
            repository: Some(info.id),
            revision: Some(info.revision),
            license: "Apache-2.0".into(),
        },
    )
    .unwrap();
    let fp = ot_encoder::runner::footprint_at(&manifest, Precision::Fp32).unwrap();
    assert!(fp.weights_bytes > 0);
    assert_eq!(w.governor.snapshot().leased_bytes(), fp.weights_bytes);
}

#[test]
fn an_idle_span_model_is_unloaded_and_loads_again_on_the_next_call() {
    let w = World::with_residency(Duration::from_millis(1), 16, Duration::ZERO);
    let model = ner(&w, Class::Bulk);
    let id = ModelId::new(tiny::GLINER);
    let texts = vec![text(1)];
    let first = model.ner(Class::Bulk, &texts, &options()).unwrap();
    assert_eq!(w.registry.state(&id), Some(ModelState::Ready));

    assert_eq!(w.registry.evict_idle(Duration::ZERO), vec![id.clone()]);
    assert_eq!(w.registry.state(&id), Some(ModelState::Absent));
    assert_eq!(
        w.governor.snapshot().leased_bytes(),
        0,
        "the lease went with it"
    );

    assert_eq!(model.ner(Class::Bulk, &texts, &options()).unwrap(), first);
    assert_eq!(w.placement.span_opens.load(Ordering::SeqCst), 2);
    assert_eq!(w.registry.state(&id), Some(ModelState::Ready));
}
