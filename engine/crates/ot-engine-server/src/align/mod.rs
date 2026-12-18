//! Word timing by CTC forced alignment: the alignment models of `[models.align]`, one per language
//! whose set is verified, and the pass the job pipeline runs after recognition when a job lists
//! the transcript's language in `AsrOptions.align_languages`.
//!
//! Alignment is optional. A language whose set is not verified at its `dir` is not served (the
//! reason is logged and `/healthz` lists only the served ones). The model runs where the Whisper
//! model runs. On the card it is a model of the card's registry ([`model`], ALIGN-VRAM): lazy,
//! leased and evicted like every other, its state in the `jobs.align` role of `/healthz`; on a
//! CPU engine the FP32 host reference is loaded at start and kept, and a verified set that fails
//! to load there is a fault returned as one.

pub mod model;
mod pass;

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use ot_engine_align::{AlignDevice, AlignProvenance, Aligner, load_aligner};
use ot_engine_config::{EngineConfig, NativeDevice};
use ot_engine_core::EngineError;
use ot_engine_core::metrics::RoleLabel;
use ot_engine_gpu::{ModelHandle, ModelId, ModelRegistry};

use crate::models::manifest::Manifest;
use crate::models::provision::{self, State};
use crate::role_health::RoleSet;

pub(crate) use model::AlignModel;
pub(crate) use pass::align_segments;

/// The feature a served alignment model adds.
pub(crate) const ALIGN_FEATURE: &str = "jobs.align";

/// Where a served language's aligner lives.
#[derive(Clone)]
enum Source {
    /// Loaded at start and kept (the host reference of a CPU engine, and tests).
    Fixed(Arc<Aligner>),
    /// A model of the card's registry, loaded when first needed.
    Registry {
        registry: ModelRegistry,
        id: ModelId,
    },
}

/// One served language: where its aligner is and the provenance it stamps.
#[derive(Clone)]
pub(crate) struct ServedAligner {
    source: Source,
    word_timing: String,
}

impl std::fmt::Debug for ServedAligner {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ServedAligner")
            .field("word_timing", &self.word_timing)
            .finish_non_exhaustive()
    }
}

impl ServedAligner {
    /// `Provenance.word_timing` of what it re-times.
    #[must_use]
    pub(crate) fn word_timing(&self) -> &str {
        &self.word_timing
    }

    /// The room check, before any work for it is done.
    ///
    /// # Errors
    ///
    /// `FAILED_PRECONDITION` (`exceeds_vram_budget`, not retryable) when the model can never be
    /// held under the VRAM budget, the answer every model of the card gives.
    pub(crate) fn admit(&self) -> Result<(), EngineError> {
        match &self.source {
            Source::Fixed(_) => Ok(()),
            Source::Registry { registry, id } => model::admit(registry, id),
        }
    }

    /// The aligner, loaded now when it is not on the card; held (never evicted) until the
    /// returned value drops. Blocking: call it on the blocking pool.
    ///
    /// # Errors
    ///
    /// `RESOURCE_EXHAUSTED` when room cannot be made within `admission.load_wait_s`,
    /// `UNAVAILABLE` when the load fails.
    pub(crate) fn acquire(&self) -> Result<HeldAligner, EngineError> {
        Ok(HeldAligner(match &self.source {
            Source::Fixed(a) => Held::Fixed(Arc::clone(a)),
            Source::Registry { registry, id } => Held::Registry(model::acquire(registry, id)?),
        }))
    }
}

enum Held {
    Fixed(Arc<Aligner>),
    Registry(ModelHandle),
}

/// An aligner in use: a model of the registry is not evicted while one is held.
pub(crate) struct HeldAligner(Held);

impl std::fmt::Debug for HeldAligner {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let held = match self.0 {
            Held::Fixed(_) => "fixed",
            Held::Registry(_) => "registry",
        };
        f.debug_tuple("HeldAligner").field(&held).finish()
    }
}

impl HeldAligner {
    /// The aligner.
    ///
    /// # Errors
    ///
    /// `INTERNAL` when the registry holds another model under its id.
    pub(crate) fn aligner(&self) -> Result<&Aligner, EngineError> {
        match &self.0 {
            Held::Fixed(a) => Ok(a),
            Held::Registry(handle) => model::aligner(handle),
        }
    }
}

/// The served alignment models by ISO 639-1 code.
#[derive(Debug, Default)]
pub struct Alignment {
    by_language: BTreeMap<String, ServedAligner>,
}

/// The languages with a pinned set: `(code, model set, its directory in the config)`.
fn languages(cfg: &EngineConfig) -> [(&'static str, &'static str, &str); 1] {
    [("en", "align-en", cfg.models.align.en.dir.as_str())]
}

impl Alignment {
    /// The served languages, sorted.
    #[must_use]
    pub(crate) fn languages(&self) -> Vec<String> {
        self.by_language.keys().cloned().collect()
    }

    /// Whether nothing is served.
    #[must_use]
    pub(crate) fn is_empty(&self) -> bool {
        self.by_language.is_empty()
    }

    /// An alignment over `aligner` for `language`, stamped `word_timing`, loaded and kept (tests
    /// and the CPU engine).
    #[must_use]
    pub fn with(self, language: &str, aligner: Aligner, word_timing: String) -> Self {
        self.serving(language, Source::Fixed(Arc::new(aligner)), word_timing)
    }

    /// An alignment over `model` for `language`, registered with `registry` as `id` and loaded
    /// on first use.
    ///
    /// # Errors
    ///
    /// The set's files do not describe a wav2vec2 model, or `id` is registered twice.
    pub(crate) fn with_registry(
        self,
        language: &str,
        (registry, id): (&ModelRegistry, &str),
        model: AlignModel,
        word_timing: String,
    ) -> Result<Self, String> {
        let id = model::register(registry, id, model)?;
        let source = Source::Registry {
            registry: registry.clone(),
            id,
        };
        Ok(self.serving(language, source, word_timing))
    }

    fn serving(mut self, language: &str, source: Source, word_timing: String) -> Self {
        self.by_language.insert(
            language.to_owned(),
            ServedAligner {
                source,
                word_timing,
            },
        );
        self
    }

    /// Adds the `jobs.align` role to `roles` when a language is served, by its registry models.
    pub(crate) fn report_roles(&self, roles: &mut RoleSet) {
        for served in self.by_language.values() {
            match &served.source {
                Source::Fixed(_) => roles.served(RoleLabel::JobsAlign),
                Source::Registry { id, .. } => roles.served_by(RoleLabel::JobsAlign, id.as_str()),
            }
        }
    }

    /// The aligner for `language`, when one is served.
    #[must_use]
    pub(crate) fn get(&self, language: &str) -> Option<ServedAligner> {
        self.by_language.get(language).cloned()
    }

    /// The aligner a job gets: the transcript's `language` when the job listed it and it is
    /// served.
    #[must_use]
    pub(crate) fn pick(&self, language: &str, asked: &[String]) -> Option<ServedAligner> {
        if !asked.iter().any(|a| a.eq_ignore_ascii_case(language)) {
            return None;
        }
        self.get(language)
    }
}

/// Where the alignment models run: where the Whisper model runs.
#[must_use]
pub(crate) const fn device(native: NativeDevice) -> AlignDevice {
    match native {
        NativeDevice::Cpu => AlignDevice::Host,
        NativeDevice::Cuda => AlignDevice::Cuda { ordinal: 0 },
    }
}

/// Every language whose set is verified at its `dir`: on the card registered with `registry`
/// (loaded on first use), on the host loaded now.
///
/// # Errors
///
/// The reason a verified set cannot be registered or loaded, or a card-side model with no card
/// registry.
pub(crate) fn load_from_config(
    cfg: &EngineConfig,
    registry: Option<&ModelRegistry>,
) -> Result<Alignment, String> {
    let device = device(cfg.models.whisper_large_v3_turbo.native.device);
    let max_chunk_s = cfg.models.align.max_chunk_seconds;
    let manifest = Manifest::embedded().map_err(|e| e.to_string())?;
    let mut out = Alignment::default();
    for (language, set_name, dir) in languages(cfg) {
        let key = format!("models.align.{language}.dir");
        let status = provision::serve_status(set_name, &key, Path::new(dir));
        if status.state != State::Verified {
            tracing::info!(
                language,
                state = status.state.as_str(),
                reason = %status.reason,
                "no alignment model for this language; Whisper's word times stand"
            );
            continue;
        }
        let set = manifest.set(set_name).map_err(|e| e.to_string())?;
        let provenance = AlignProvenance {
            repository: set.repository.clone(),
            revision: set.revision.clone(),
            license: set.license.clone(),
        };
        let word_timing = format!("ctc-align:{}@{}", set.repository, set.revision);
        let model = AlignModel {
            dir: PathBuf::from(dir),
            provenance,
            device,
            max_chunk_s,
        };
        out = match (device, registry) {
            (AlignDevice::Cuda { .. }, Some(registry)) => out
                .with_registry(language, (registry, set_name), model, word_timing.clone())
                .map_err(|e| format!("the alignment model for {language}: {e}"))?,
            (AlignDevice::Cuda { .. }, None) => {
                return Err(format!(
                    "the alignment model for {language} runs on the card, and no card is open"
                ));
            }
            (AlignDevice::Host, _) => {
                let aligner = load_aligner(&model.dir, &model.provenance, device, max_chunk_s)
                    .map_err(|e| format!("the alignment model for {language}: {e}"))?;
                out.with(language, aligner, word_timing.clone())
            }
        };
        tracing::info!(language, ?device, max_chunk_s, %word_timing, "alignment model served");
    }
    Ok(out)
}

#[cfg(test)]
mod tests;
