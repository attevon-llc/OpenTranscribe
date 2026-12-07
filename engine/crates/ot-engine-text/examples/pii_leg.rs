//! The CPU leg of `Text.DetectPii` and `Text.Ner` (plan section 5.3): spaCy and the Presidio
//! port through the whole `Text` service, the replies written in the Presidio oracle's layout.
//!
//! ```text
//! cargo run --release -p ot-engine-text --example pii_leg -- <request.json> <reply.json>
//! ```
//!
//! The request: `package` (the `[sets.spacy]` wheel), `threads`, `set` and `units`
//! (`[{id, text}]`, the oracle's 2,000-character chunks). The reply: `sets.<set>` as
//! `[{id, full: [[entity, start, end, score, recognizer]]}]` (DetectPii, backfill class) and
//! `ents` as `{id: [[label, start, end]]}` (Ner over every spaCy label), and the wall times.

#![expect(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "a leg binary: any failure must stop it"
)]

use std::path::PathBuf;
use std::time::Instant;

use ot_engine_core::{Class, FairnessKey, Readiness};
use ot_engine_text::native::{NativeSets, build};
use ot_engine_text::{
    Admit, LaneConfig, MAX_TEXTS, ModelInfo, NerOptions, RoleSelection, TextService,
};
use serde_json::{Value, json};

/// en_core_web_sm's entity labels (OntoNotes 5).
const LABELS: [&str; 18] = [
    "CARDINAL",
    "DATE",
    "EVENT",
    "FAC",
    "GPE",
    "LANGUAGE",
    "LAW",
    "LOC",
    "MONEY",
    "NORP",
    "ORDINAL",
    "ORG",
    "PERCENT",
    "PERSON",
    "PRODUCT",
    "QUANTITY",
    "TIME",
    "WORK_OF_ART",
];

fn service(req: &Value) -> TextService {
    let sets = NativeSets {
        spacy: Some((
            PathBuf::from(req["package"].as_str().expect("package")),
            ModelInfo {
                id: "spacy/en_core_web_sm".into(),
                revision: "en_core_web_sm-3.8.0".into(),
            },
        )),
        cpu_threads: usize::try_from(req["threads"].as_u64().unwrap_or(4)).unwrap(),
        ..NativeSets::default()
    };
    let (backends, skipped) = build(None, &sets, &RoleSelection::All);
    assert!(skipped.is_empty(), "{skipped:?}");
    let ready = Readiness::new();
    ready.set_ready();
    TextService::start(
        backends,
        &RoleSelection::All,
        LaneConfig {
            queue_size: 4096,
            workers: 4,
            backfill_min_share: 0.05,
            backfill_max_running: None,
        },
        ready,
    )
    .unwrap()
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let req: Value = serde_json::from_str(&std::fs::read_to_string(&args[1]).unwrap()).unwrap();
    let units: Vec<(String, String)> = req["units"]
        .as_array()
        .unwrap()
        .iter()
        .map(|u| {
            (
                u["id"].as_str().unwrap().into(),
                u["text"].as_str().unwrap().into(),
            )
        })
        .collect();
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(4)
        .enable_all()
        .build()
        .unwrap();
    let reply = rt.block_on(async {
        let s = service(&req);
        let admit = Admit {
            class: Class::Backfill,
            key: FairnessKey::default(),
        };
        let options = NerOptions {
            labels: LABELS.iter().map(|l| (*l).to_owned()).collect(),
            threshold: 0.5,
            flat_ner: true,
            multi_label: false,
        };
        let (mut rows, mut ents) = (Vec::new(), serde_json::Map::new());
        let (mut pii_s, mut ner_s) = (0.0, 0.0);
        for batch in units.chunks(MAX_TEXTS) {
            let texts: Vec<String> = batch.iter().map(|(_, t)| t.clone()).collect();
            let t0 = Instant::now();
            let pii = s
                .detect_pii(admit, texts.clone(), "en".into(), None)
                .await
                .unwrap();
            pii_s += t0.elapsed().as_secs_f64();
            let t1 = Instant::now();
            let ner = s
                .ner(admit, "spacy/en_core_web_sm", texts, options.clone())
                .await
                .unwrap();
            ner_s += t1.elapsed().as_secs_f64();
            for (((id, _), spans), found) in batch.iter().zip(pii.items).zip(ner.items) {
                let full: Vec<Value> = spans
                    .iter()
                    .map(|r| json!([r.entity, r.start, r.end, r.score, r.recognizer]))
                    .collect();
                rows.push(json!({"id": id, "full": full}));
                let e: Vec<Value> = found
                    .iter()
                    .map(|r| json!([r.entity, r.start, r.end]))
                    .collect();
                ents.insert(id.clone(), Value::Array(e));
            }
        }
        let set = req["set"].as_str().unwrap_or("b3").to_owned();
        json!({
            "sets": {set: rows},
            "ents": ents,
            "revision": ot_pii::PII_REVISION,
            "wall_s": {"pii": pii_s, "ner": ner_s},
        })
    });
    std::fs::write(&args[2], serde_json::to_string(&reply).unwrap()).unwrap();
}
