//! The GPU leg of the native encoders (plan section 5.3): a model set through the whole `Text`
//! service on the card, the replies written as JSON for the parity harness.
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
//!   cargo run --release -p ot-engine-text --features kernels,test-fakes --example text_leg -- \
//!   <request.json> <reply.json>
//! ```
//!
//! The request names the role, the set (`set`, `dir`, `repository`, `revision`) and the calls:
//! `{"texts": [...]}` for classify and embed, `{"query": .., "passages": [..]}` for rerank. Every
//! call is submitted at once (interactive class), so the runner batches them as production
//! would. The reply holds, per call, `scores` (every label, activated), `logits` or `vectors`,
//! and the leg's wall time and the arena and weights leases. The governor's card is a fake of
//! `budget_mb` (11,500 by default): this leg measures parity, not the budget.

#![expect(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    reason = "a leg binary: any failure must stop it"
)]

use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};

use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{Class, FairnessKey, Readiness};
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::{
    EvictingGovernor, Governor, ModelRegistry, RegistrySettings, SystemClock, VramBudget,
};
use ot_engine_text::native::{
    CudaPlacement, EncoderPool, EncoderSpec, NativeSets, PoolSettings, build,
};
use ot_engine_text::{Admit, LaneConfig, ModelInfo, Role, RoleSelection, TextService};
use serde_json::{Value, json};

fn spec(req: &Value) -> (Role, EncoderSpec) {
    let s = |k: &str| req[k].as_str().expect(k).to_owned();
    let role = match s("role").as_str() {
        "classify" => Role::Classify,
        "rerank" => Role::Rerank,
        "embed" => Role::Embed,
        other => panic!("role {other}"),
    };
    let spec = EncoderSpec {
        set: s("set"),
        info: ModelInfo {
            id: s("repository"),
            revision: s("revision"),
        },
        dir: PathBuf::from(s("dir")),
        license: "Apache-2.0".into(),
        class: Class::Interactive,
    };
    (role, spec)
}

/// The pool on the card, its fake-budget governor and the placement (for the arena lease).
fn pool(req: &Value) -> (EncoderPool, Arc<EvictingGovernor>, Arc<CudaPlacement>) {
    let budget_mb = req["budget_mb"].as_u64().unwrap_or(11_500);
    let bytes = budget_mb << 20;
    let governor = Arc::new(
        EvictingGovernor::new(
            VramBudget {
                vram_budget_mb: budget_mb,
                headroom_mb: 0,
                reserved_external_mb: 0,
                pcm_arena_mb: 0,
            },
            Arc::new(FakeProbe::new(bytes, bytes)),
        )
        .unwrap(),
    );
    let registry = ModelRegistry::new(
        Arc::clone(&governor),
        Arc::new(SystemClock),
        RegistrySettings {
            min_residency: Duration::from_secs(120),
            load_wait: Duration::from_secs(120),
            load_order: Vec::new(),
        },
    );
    let placement = Arc::new(CudaPlacement::new(
        0,
        Arc::clone(&governor) as Arc<dyn Governor>,
        req["tune_dir"].as_str().map(PathBuf::from),
    ));
    let pool = EncoderPool::new(
        registry,
        Arc::clone(&governor),
        Arc::clone(&placement) as _,
        Arc::new(SystemClock),
        (
            PoolSettings {
                max_batch: 16,
                max_queue_delay: Duration::from_millis(2),
                queue_size: 4096,
                backfill_min_share: 0.05,
                idle_evict: None,
            },
            Arc::new(EngineMetrics::default()),
        ),
    );
    (pool, governor, placement)
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let req: Value = serde_json::from_str(&std::fs::read_to_string(&args[1]).unwrap()).unwrap();
    let (pool, governor, placement) = pool(&req);
    let (role, spec) = spec(&req);
    let model_id = spec.info.id.clone();
    let sets = NativeSets {
        encoders: vec![(role, spec)],
        ..NativeSets::default()
    };
    let (backends, skipped) = build(Some(&pool), &sets, &RoleSelection::All);
    assert!(skipped.is_empty(), "{skipped:?}");
    let reply = serve(backends, role, &model_id, &req);
    let mut reply = reply;
    reply["arena_bytes"] = json!(placement.arena_bytes());
    reply["leased_bytes"] = json!(governor.snapshot().leased_bytes());
    std::fs::write(&args[2], serde_json::to_string(&reply).unwrap()).unwrap();
}

/// Every call of `req` at once through a ready service; the replies in order and the wall time.
fn serve(backends: ot_engine_text::Backends, role: Role, model_id: &str, req: &Value) -> Value {
    let model_id = model_id.to_owned();
    let req = req.clone();
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(8)
        .enable_all()
        .build()
        .unwrap();
    let ready = Readiness::new();
    ready.set_ready();
    rt.block_on(async move {
        let s = Arc::new(
            TextService::start(
                backends,
                &RoleSelection::All,
                LaneConfig {
                    queue_size: 4096,
                    workers: 16,
                    backfill_min_share: 0.05,
                    backfill_max_running: None,
                },
                ready,
            )
            .unwrap(),
        );
        let admit = Admit {
            class: Class::Interactive,
            key: FairnessKey::default(),
        };
        let started = Instant::now();
        let calls: Vec<_> = req["calls"]
            .as_array()
            .unwrap()
            .iter()
            .cloned()
            .map(|call| {
                let (s, id) = (Arc::clone(&s), model_id.clone());
                let strings = |v: &Value| -> Vec<String> {
                    v.as_array()
                        .map(|a| a.iter().map(|t| t.as_str().unwrap().to_owned()).collect())
                        .unwrap_or_default()
                };
                tokio::spawn(async move {
                    match role {
                        Role::Classify => {
                            let r = s
                                .classify(admit, &id, strings(&call["texts"]))
                                .await
                                .unwrap();
                            json!({"scores": r.items})
                        }
                        Role::Rerank => {
                            let q = call["query"].as_str().unwrap().to_owned();
                            let r = s
                                .rerank(admit, &id, q, strings(&call["passages"]))
                                .await
                                .unwrap();
                            json!({"logits": r.items})
                        }
                        _ => {
                            let r = s.embed(admit, &id, strings(&call["texts"])).await.unwrap();
                            json!({"vectors": r.items.vectors})
                        }
                    }
                })
            })
            .collect();
        let mut out = Vec::new();
        for c in calls {
            out.push(c.await.unwrap());
        }
        json!({"calls": out, "wall_s": started.elapsed().as_secs_f64()})
    })
}
