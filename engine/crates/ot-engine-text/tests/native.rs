//! The native backends on the host reference, through the `Text` service: the tiny seeded
//! BERT models of `ot-encoder`'s fixtures (`scripts/encoder_oracle/tiny_bert.py`) with a
//! WordLevel `tokenizer.json` over their 64-token vocabulary.
//!
//! - each role's reply equals the model's own output for the same tokens;
//! - concurrent calls share one loaded instance (one load) and one forward pass (one batch);
//! - the registry's weights lease is the footprint `ot-encoder` computes before loading.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]

mod common;

use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::Duration;

use common::{BULK, World, encoded_rows, host_output, texts};
use ot_encoder::Output;
use ot_engine_core::{Class, FairnessKey};
use ot_engine_gpu::{Governor, ModelId, ModelState};
use ot_engine_text::{Admit, Role};

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn classify_equals_the_models_own_scores() {
    let w = World::new(Duration::from_millis(1), 16);
    let s = w.service(&[(Role::Classify, "bert-cls")]);
    let input = texts(&["t4 t5 t6", "t9", "t10 t11 t12 t13 t14 t60"]);
    let got = s
        .classify(BULK, "tiny/bert-cls", input.clone())
        .await
        .unwrap();
    assert_eq!(got.revision, "rev-bert-cls");
    let (rows, types) = encoded_rows(&w.dir("bert-cls"), &input, None);
    let Output::Scores { labels, scores, .. } = host_output("bert-cls", &rows, types) else {
        panic!("a classifier");
    };
    for (r, item) in got.items.iter().enumerate() {
        for (c, label) in labels.iter().enumerate() {
            assert_eq!(
                item[label],
                f64::from(scores[r * labels.len() + c]),
                "{r} {label}"
            );
        }
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn rerank_equals_the_cross_encoders_own_logits() {
    let w = World::new(Duration::from_millis(1), 16);
    let s = w.service(&[(Role::Rerank, "bert-ce")]);
    let passages = texts(&["t7 t8", "t5", "t20 t21 t22"]);
    let got = s
        .rerank(BULK, "tiny/bert-ce", "t5 t6".into(), passages.clone())
        .await
        .unwrap();
    let (rows, types) = encoded_rows(&w.dir("bert-ce"), &passages, Some("t5 t6"));
    assert!(
        types.as_ref().is_some_and(|t| t[0].contains(&1)),
        "pair types"
    );
    let Output::Scores { logits, .. } = host_output("bert-ce", &rows, types) else {
        panic!("a cross-encoder");
    };
    let want: Vec<f64> = logits.iter().map(|&l| f64::from(l)).collect();
    assert_eq!(got.items, want);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn embed_equals_the_models_own_vectors() {
    let w = World::new(Duration::from_millis(1), 16);
    let s = w.service(&[(Role::Embed, "bert-st")]);
    let input = texts(&["t4 t40", "t33 t34 t35"]);
    let got = s.embed(BULK, "tiny/bert-st", input.clone()).await.unwrap();
    let (rows, types) = encoded_rows(&w.dir("bert-st"), &input, None);
    let tokens: usize = rows.iter().map(Vec::len).sum();
    let Output::Embeddings { dim, values } = host_output("bert-st", &rows, types) else {
        panic!("an embedder");
    };
    let want: Vec<Vec<f32>> = values.chunks(dim).map(<[f32]>::to_vec).collect();
    assert_eq!(got.items.vectors, want);
    assert_eq!(got.items.prompt_tokens, tokens as u64);
    assert_eq!(s.embedders()[0].info().dimension, dim);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 8)]
async fn concurrent_calls_share_one_loaded_instance_and_one_pass() {
    // The batcher waits up to 2 s for 6 calls to join; the 6 calls arrive within it.
    let n = 6;
    let w = World::new(Duration::from_secs(2), u32::try_from(n).unwrap());
    let s = Arc::new(w.service(&[(Role::Embed, "bert-st")]));
    assert_eq!(
        w.registry.state(&ModelId::new("bert-st")),
        Some(ModelState::Absent),
        "lazy: nothing loads before the first call"
    );
    let calls: Vec<_> = (0..n)
        .map(|i| {
            let s = Arc::clone(&s);
            tokio::spawn(async move {
                let admit = Admit {
                    class: Class::Interactive,
                    key: FairnessKey([u8::try_from(i).unwrap(); 16]),
                };
                s.embed(admit, "tiny/bert-st", texts(&["t4 t5", "t6"]))
                    .await
            })
        })
        .collect();
    let mut replies = Vec::new();
    for c in calls {
        replies.push(c.await.unwrap().unwrap());
    }
    assert!(replies.windows(2).all(|r| r[0].items == r[1].items));
    assert_eq!(w.placement.opens.load(Ordering::SeqCst), 1, "one load");
    assert_eq!(w.placement.passes.load(Ordering::SeqCst), 1, "one pass");
    assert_eq!(
        w.placement.max_rows.load(Ordering::SeqCst),
        2 * n,
        "every call's rows"
    );
    assert_eq!(
        w.registry.state(&ModelId::new("bert-st")),
        Some(ModelState::Ready)
    );
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn the_weights_lease_is_the_footprint_known_before_loading() {
    let w = World::new(Duration::from_millis(1), 16);
    let s = w.service(&[(Role::Classify, "bert-cls")]);
    assert_eq!(w.governor.snapshot().leased_bytes(), 0);
    s.classify(BULK, "tiny/bert-cls", texts(&["t4"]))
        .await
        .unwrap();
    let want = common::footprint("bert-cls").weights_bytes;
    assert!(want > 0);
    assert_eq!(w.governor.snapshot().leased_bytes(), want);
}
