//! The native backends on tiny models (feature `test-fakes`): `ot-encoder`'s seeded tiny BERT
//! fixtures (`scripts/bench/encoder_oracle/tiny_bert.py`) as model sets, with a WordLevel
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
pub(crate) fn tokenizer_json() -> String {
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

/// `ot-encoder`'s tiny GLiNER (`scripts/bench/encoder_oracle/relpos_refs.py tiny`: a two-layer
/// DeBERTa-v2 of width 32, max width 4, class token 5), as a span set.
pub const GLINER: &str = "deberta-gliner";

/// A WordLevel tokenizer for the tiny GLiNER: `[PAD]` 0, `[UNK]` 1, `[CLS]` 2, `[SEP]` 3,
/// `<<SEP>>` 4, `<<ENT>>` 5 (its class token) and the words `t6` .. `t63`.
#[must_use]
pub(crate) fn gliner_tokenizer_json() -> String {
    let special = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "<<SEP>>", "<<ENT>>"];
    let mut vocab = serde_json::Map::new();
    for (i, s) in special.iter().enumerate() {
        vocab.insert((*s).to_owned(), i.into());
    }
    for i in 6..64 {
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

/// The tiny GLiNER as a span set under `root/deberta-gliner`: its weights, its
/// `gliner_config.json` with the prompt tokens the text side reads, and
/// [`gliner_tokenizer_json`]; the existing directory when it was made before.
///
/// # Errors
///
/// The I/O error of a copy or write, or a config that is not JSON.
pub fn gliner_set_dir(root: &Path) -> std::io::Result<PathBuf> {
    let dir = root.join(GLINER);
    if !dir.exists() {
        let from = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../ot-encoder/tests/fixtures/tiny-relpos")
            .join(GLINER);
        std::fs::create_dir_all(&dir)?;
        std::fs::copy(
            from.join("model.safetensors"),
            dir.join("model.safetensors"),
        )?;
        let text = std::fs::read_to_string(from.join("gliner_config.json"))?;
        let mut config: serde_json::Value = serde_json::from_str(&text)
            .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
        if let Some(map) = config.as_object_mut() {
            map.insert("ent_token".into(), "<<ENT>>".into());
            map.insert("sep_token".into(), "<<SEP>>".into());
            map.insert("words_splitter_type".into(), "whitespace".into());
        }
        std::fs::write(dir.join("gliner_config.json"), config.to_string())?;
        std::fs::write(dir.join("tokenizer.json"), gliner_tokenizer_json())?;
    }
    Ok(dir)
}

/// The tiny GLiNER's span spec under `root`, evicted in `class`.
///
/// # Errors
///
/// As [`gliner_set_dir`].
pub fn gliner_spec(root: &Path, class: Class) -> std::io::Result<EncoderSpec> {
    Ok(EncoderSpec {
        set: GLINER.to_owned(),
        info: info(GLINER),
        dir: gliner_set_dir(root)?,
        license: "Apache-2.0".into(),
        class,
    })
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
    pool_with_residency(placement, (delay, max_batch), Duration::from_secs(120))
}

/// [`pool`] whose models may be evicted once `min_residency` after their last use (the idle
/// reaper's tests use zero).
///
/// # Panics
///
/// Never: the fake budget is valid.
#[must_use]
pub fn pool_with_residency(
    placement: Arc<dyn Placement>,
    (delay, max_batch): (Duration, u32),
    min_residency: Duration,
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
            min_residency,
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
