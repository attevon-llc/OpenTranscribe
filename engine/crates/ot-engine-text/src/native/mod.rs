//! The real backends of the `Text` service (lane RF-T2, full-pipeline plan sections 3.3 and 6).
//!
//! - [`encoder`]: every encoder (toxicity, reranker, embedder) loaded **once per card** through
//!   the engine's model registry, with its weights leased from the VRAM governor before they
//!   are read, lazily on the first call, evicted by class and recency or when idle, and
//!   batched dynamically by length bucket on one runner thread per model.
//! - [`span`]: GLiNER's span model registered the same way (weights lease, the shared arena,
//!   lazy load, class-ordered and idle eviction, a batching runner), with
//!   [`crate::gliner::GlinerModel`]'s text side around it as a span NER for `Text.Ner` and
//!   `DetectPii`'s `use_ner`.
//! - [`placement`]: where the encoders run (the card, FP16 on the engine's kernels, with the
//!   shared activation arena leased once and the product algorithms persisted per device; or
//!   the host, the native CPU backend in FP32).
//! - [`roles`]: `Classify`, `Rerank` and `EmbedText` over an encoder and its tokenizer.
//! - [`spacy`]: `en_core_web_sm` on `ot-spacy` (inside `ot_pii::Pipeline`) on a bounded CPU
//!   pool, and `Ner` over it.
//! - [`pii`]: `DetectPii` on the Presidio port over the same load.
//! - [`lexical`]: `Stem`, `Stopwords` and `WordTokens`: Snowball, NLTK's stopword lists and
//!   `word_tokenize`.
//! - [`punkt`]: `Sentences` on the Punkt port of `ot-engine-assemble`, with NLTK's model of each
//!   language and the fallback for scripts punkt cannot read.
//!
//! [`build`] turns a deployment's model sets into [`Backends`], loading only the roles the
//! process serves ([`RoleSelection::wants`]).

pub mod encoder;
pub mod lexical;
mod metrics;
pub mod pii;
pub mod placement;
pub mod punkt;
pub mod roles;
pub mod spacy;
pub mod span;

use std::path::PathBuf;
use std::sync::Arc;

pub use encoder::{EncoderModel, EncoderPool, EncoderSpec, NativeError, PoolSettings};
pub use lexical::NltkLexical;
pub use pii::PresidioPii;
pub use placement::{CpuPlacement, CudaPlacement, HostPlacement, Placement};
pub use punkt::PunktSentences;
pub use roles::EncoderRole;
pub use spacy::{CpuPool, SpacyNer, SpacyNlp};
pub use span::SpanModel;

use crate::backend::{Backends, ModelInfo};
use crate::gliner::GlinerModel;
use crate::roles::{Role, RoleSelection};

/// What a deployment asks the native backends for.
#[derive(Debug, Clone, Default)]
pub struct NativeSets {
    /// Encoder sets and the role each serves.
    pub encoders: Vec<(Role, EncoderSpec)>,
    /// GLiNER span sets (`text.ner`): span NER models for `Text.Ner` and `DetectPii`'s
    /// `use_ner`.
    pub ners: Vec<EncoderSpec>,
    /// spaCy's package (the `[sets.spacy]` wheel, or an unpacked directory) and what `Ner`
    /// replies report, for `Ner` and `DetectPii`.
    pub spacy: Option<(PathBuf, ModelInfo)>,
    /// NLTK's `punkt_tab` directory (one directory per language), for `Sentences`.
    pub punkt: Option<PathBuf>,
    /// Threads of the CPU pool spaCy runs on.
    pub cpu_threads: usize,
}

/// The backends of `sets` (the encoders on `pool`), for the roles `selection` serves. A set
/// that cannot be registered or loaded is left out and its reason returned, so the engine
/// serves what it can and reports the rest (a role named in `text.roles` without a backend
/// leaves it not ready). Without a pool no encoder is served.
#[must_use]
pub fn build(
    pool: Option<&EncoderPool>,
    sets: &NativeSets,
    selection: &RoleSelection,
) -> (Backends, Vec<String>) {
    let mut backends = Backends::default();
    let mut skipped = Vec::new();
    for (role, spec) in &sets.encoders {
        if !selection.wants(*role) {
            continue;
        }
        let Some(pool) = pool else {
            skipped.push(format!("{}: no encoder device", spec.set));
            continue;
        };
        let dtype = match pool.placement().dtype() {
            ot_encoder::manifest::WeightDtype::F16 => "float16",
            ot_encoder::manifest::WeightDtype::F32 => "float32",
            ot_encoder::manifest::WeightDtype::I8 => "int8",
        };
        let made = pool.add(spec).map_err(|e| e.to_string()).and_then(|m| {
            EncoderRole::new(m, &spec.dir, dtype).map_err(|e| format!("{}: {e}", spec.set))
        });
        let encoder = match made {
            Ok(e) => Arc::new(e),
            Err(reason) => {
                skipped.push(reason);
                continue;
            }
        };
        match role {
            Role::Classify => backends.classifiers.push(encoder),
            Role::Rerank => backends.rerankers.push(encoder),
            Role::Embed => backends.embedders.push(encoder),
            other => skipped.push(format!("{}: an encoder cannot serve {other}", spec.set)),
        }
    }
    let wants_ner = selection.wants(Role::Ner) || selection.wants(Role::Pii);
    for spec in sets.ners.iter().filter(|_| wants_ner) {
        let Some(pool) = pool else {
            skipped.push(format!("{}: no encoder device", spec.set));
            continue;
        };
        let made = pool
            .add_span(spec)
            .map_err(|e| e.to_string())
            .and_then(|m| {
                GlinerModel::on(&spec.dir, spec.info.clone(), Box::new(m))
                    .map_err(|e| format!("{}: {e}", spec.set))
            });
        match made {
            Ok(model) => backends.ners.push(Arc::new(model)),
            Err(reason) => skipped.push(reason),
        }
    }
    let wants_spacy = wants_ner;
    if let (true, Some((package, info))) = (wants_spacy, &sets.spacy) {
        let pool = Arc::new(CpuPool::new(sets.cpu_threads));
        match SpacyNlp::load(package, info.clone(), pool) {
            Ok(nlp) => {
                let nlp = Arc::new(nlp);
                if selection.wants(Role::Ner) {
                    backends.ners.push(Arc::new(SpacyNer(Arc::clone(&nlp))));
                }
                if selection.wants(Role::Pii) {
                    backends.pii = Some(Arc::new(PresidioPii(nlp)));
                }
            }
            Err(e) => skipped.push(format!("spaCy {}: {e}", package.display())),
        }
    }
    if let (true, Some(dir)) = (selection.wants(Role::Sentences), &sets.punkt) {
        match PunktSentences::load(dir) {
            Ok(p) => backends.sentences = Some(Arc::new(p)),
            Err(e) => skipped.push(format!("Punkt {}: {e}", dir.display())),
        }
    }
    if let (true, Some(dir)) = (selection.wants(Role::Lexical), &sets.punkt) {
        match NltkLexical::load(dir) {
            Ok(l) => backends.lexical = Some(Arc::new(l)),
            Err(e) => skipped.push(format!("lexical {}: {e}", dir.display())),
        }
    }
    (backends, skipped)
}
