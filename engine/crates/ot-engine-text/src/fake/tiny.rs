//! The native backends on tiny models (feature `test-fakes`): `ot-encoder`'s seeded tiny BERT
//! fixtures (`scripts/encoder_oracle/tiny_bert.py`) as model sets, with a WordLevel
//! `tokenizer.json` over their 64-token vocabulary, on the host reference and a fake 8 GiB card.
//! The engine's own tests and the server's run the real code path (registry, batcher, runner,
//! tokenizer, encoder) on them, with no GPU and no download.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::Class;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::{EvictingGovernor, ModelRegistry, RegistrySettings, SystemClock, VramBudget};

use crate::backend::ModelInfo;
use crate::native::{EncoderPool, EncoderSpec, NativeSets, Placement, PoolSettings};
use crate::roles::Role;

/// The tiny models: a three-label sigmoid classifier, a one-logit cross-encoder and a
/// mean-pooled, normalized sentence embedder.
pub const CLASSIFIER: &str = "bert-cls";
/// See [`CLASSIFIER`].
pub const CROSS_ENCODER: &str = "bert-ce";
/// See [`CLASSIFIER`].
pub const EMBEDDER: &str = "bert-st";

/// The longest row of the tiny models (their position table).
pub const MAX_TOKENS: usize = 40;

/// `ot-encoder`'s fixture directory of tiny model `name`.
#[must_use]
pub fn source(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../ot-encoder/tests/fixtures/tiny")
        .join(name)
}

/// A WordLevel tokenizer over the tiny models' 64 ids: `[PAD]` 0, `[UNK]` 1, `[CLS]` 2,
/// `[SEP]` 3, and the words `t4` .. `t63`; BERT's single and pair templates.
#[must_use]
pub fn tokenizer_json() -> String {
    let special = ["[PAD]", "[UNK]", "[CLS]", "[SEP]"];
    let mut vocab = serde_json::Map::new();
    for (i, s) in special.iter().enumerate() {
        vocab.insert((*s).to_owned(), i.into());
    }
    for i in 4..64 {
        vocab.insert(format!("t{i}"), i.into());
    }
    let added: Vec<serde_json::Value> = special
        .iter()
        .enumerate()
        .map(|(i, s)| {
            serde_json::json!({"id": i, "content": s, "single_word": false, "lstrip": false,
                "rstrip": false, "normalized": false, "special": true})
        })
        .collect();
    serde_json::json!({
        "version": "1.0",
        "truncation": null,
        "padding": null,
        "added_tokens": added,
        "normalizer": null,
        "pre_tokenizer": {"type": "Whitespace"},
        "post_processor": {"type": "BertProcessing", "sep": ["[SEP]", 3], "cls": ["[CLS]", 2]},
        "decoder": null,
        "model": {"type": "WordLevel", "vocab": vocab, "unk_token": "[UNK]"}
    })
    .to_string()
}

fn copy_dir(from: &Path, to: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(to)?;
    for entry in std::fs::read_dir(from)? {
        let entry = entry?;
        let target = to.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            copy_dir(&entry.path(), &target)?;
        } else {
            std::fs::copy(entry.path(), target)?;
        }
    }
    Ok(())
}

/// Tiny model `name` as a model set under `root/<name>`, with its tokenizer files; the
/// existing directory when it was made before.
///
/// # Errors
///
/// The I/O error of a copy or write.
pub fn set_dir(root: &Path, name: &str) -> std::io::Result<PathBuf> {
    let dir = root.join(name);
    if !dir.exists() {
        copy_dir(&source(name), &dir)?;
        std::fs::write(dir.join("tokenizer.json"), tokenizer_json())?;
        std::fs::write(
            dir.join("tokenizer_config.json"),
            r#"{"pad_token": "[PAD]"}"#,
        )?;
    }
    Ok(dir)
}

/// The id and revision a tiny model answers with: `tiny/<name>`, `rev-<name>`.
#[must_use]
pub fn info(name: &str) -> ModelInfo {
    ModelInfo {
        id: format!("tiny/{name}"),
        revision: format!("rev-{name}"),
    }
}

/// The sets of `roles` under `root`, each tiny model as `tiny/<name>`.
///
/// # Errors
///
/// As [`set_dir`].
pub fn sets(root: &Path, roles: &[(Role, &str)]) -> std::io::Result<NativeSets> {
    let mut encoders = Vec::new();
    for (role, name) in roles {
        encoders.push((
            *role,
            EncoderSpec {
                set: (*name).to_owned(),
                info: info(name),
                dir: set_dir(root, name)?,
                license: "Apache-2.0".into(),
                class: Class::Bulk,
            },
        ));
    }
    Ok(NativeSets {
        encoders,
        ..NativeSets::default()
    })
}

/// A registry over a fake 8 GiB card, and a pool on `placement` whose batches wait up to
/// `delay` for at most `max_batch` calls.
///
/// # Panics
///
/// Never: the fake budget is valid.
#[must_use]
pub fn pool(
    placement: Arc<dyn Placement>,
    delay: Duration,
    max_batch: u32,
) -> (EncoderPool, Arc<EvictingGovernor>, ModelRegistry) {
    let budget = VramBudget {
        vram_budget_mb: 8192,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let bytes = 8u64 << 30;
    #[expect(clippy::expect_used, reason = "a fixed, valid budget")]
    let governor = Arc::new(
        EvictingGovernor::new(budget, Arc::new(FakeProbe::new(bytes, bytes)))
            .expect("an 8 GiB budget is valid"),
    );
    let registry = ModelRegistry::new(
        Arc::clone(&governor),
        Arc::new(SystemClock),
        RegistrySettings {
            min_residency: Duration::from_secs(120),
            load_wait: Duration::from_secs(30),
            load_order: Vec::new(),
        },
    );
    let settings = PoolSettings {
        max_batch,
        max_queue_delay: delay,
        queue_size: 64,
        backfill_min_share: 0.05,
        idle_evict: None,
    };
    let pool = EncoderPool::new(
        registry.clone(),
        Arc::clone(&governor),
        placement,
        Arc::new(SystemClock),
        (settings, Arc::new(EngineMetrics::default())),
    );
    (pool, governor, registry)
}
