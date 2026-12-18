//! Speech recognition in the engine server: the native Whisper model of the
//! configuration, one copy on the card (placed by the card's model registry) shared by every job,
//! the Silero VAD its windows are planned from, and the [`Recogniser`] the job pipeline runs.
//!
//! `register` loads it from `[models.whisper-large-v3-turbo]` (the Whisper slot: `native.model` names the model it serves) and `[vad]`, and the Parakeet
//! models of `[models.parakeet-*]` beside it when the card and the files allow; [`install`] adds a
//! loaded recogniser to the job pipeline's parts (tests pass one built on the host lane). A
//! Whisper model that cannot load leaves the engine without `jobs.asr`, and `/healthz` says why;
//! with `residency = "pinned"` it also leaves the engine not ready. A Parakeet model that cannot
//! load only leaves that model out (`parakeet_state` in `/healthz`), and the engine routes every
//! job to Whisper.

mod activate;
mod family;
mod hot_list;
mod lease;
mod load;
#[cfg(feature = "whisper-cpu")]
mod load_on_demand;
mod load_parakeet;
mod recognise;
mod route;
#[cfg(feature = "whisper-cpu")]
mod select;
mod vad;

use std::sync::Arc;

use ot_engine_config::{EngineConfig, Residency};
use ot_engine_core::metrics::{EngineMetrics, RoleLabel};

pub use lease::whisper_sizer;
use load::load_from_config;
pub(crate) use recognise::{Accepted, Decoding, LidSettings, Transcript};
pub use recognise::{ParakeetModel, Recogniser, Served, WhisperModel};
pub(crate) use vad::EarlyScan;
#[cfg(any(feature = "whisper-cpu", feature = "native-whisper"))]
pub(crate) use vad::{SileroDevice, SileroFile};
pub use vad::{VadPool, VadSource};

use crate::align::{ALIGN_FEATURE, Alignment};
use crate::diar::PipelineSizes;
use crate::ingest::Ingest;
use crate::ingest::audio::AudioIngest;
use crate::jobs::AsrPart;
use crate::routes::{Components, RouteCtx, RouteError};
use crate::settings::need;

/// The table of the Whisper slot in the configuration (`models.<SLOT>`); the model it serves is
/// `native.model`.
pub(crate) const SLOT: &str = "whisper-large-v3-turbo";
/// `Provenance.asr_provider`: `ot-engine/<runtime>`, the runtime as the model catalog names it
/// (`native`), which the app and the benchmark check.
pub(crate) const PROVIDER: &str = "ot-engine/native";

/// A loaded recogniser and what the job pipeline needs with it.
pub struct AsrWiring {
    /// The recogniser.
    pub recogniser: Arc<Recogniser>,
    /// `Provenance.asr_model`: `<engine id>@<revision of the weights>`.
    pub model: String,
    /// Fetch and decode, used when no other registration brought one.
    pub ingest: Option<Arc<dyn Ingest>>,
    /// Pipeline sizes, used when no other registration set them.
    pub sizes: PipelineSizes,
    /// The word aligners served, by language (possibly none).
    pub align: Alignment,
}

impl std::fmt::Debug for AsrWiring {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AsrWiring")
            .field("model", &self.model)
            .finish_non_exhaustive()
    }
}

/// Adds a loaded recogniser to the job pipeline's parts and to `/healthz`.
pub fn install(components: &mut Components, wiring: AsrWiring) {
    let AsrWiring {
        recogniser,
        model,
        ingest,
        sizes,
        align,
    } = wiring;
    let engine_id = recogniser.descriptor().engine_id.clone();
    let on_demand = recogniser.on_demand_ids();
    components.transcription_models.push(engine_id.clone());
    components
        .transcription_models
        .extend(on_demand.iter().cloned());
    components.live_asr.extend(recogniser.live_sources());
    components.loaded_models.push(engine_id);
    components.loaded_models.extend(on_demand);
    components
        .health
        .insert("asr_state".into(), serde_json::json!("ready"));
    components
        .health
        .insert("asr_model".into(), serde_json::json!(model));
    if !align.is_empty() {
        components.features.push(ALIGN_FEATURE);
    }
    components.health.insert(
        "align_languages".into(),
        serde_json::json!(align.languages()),
    );
    let parts = &mut components.jobs;
    if parts.ingest.is_none() {
        parts.ingest = ingest;
    }
    if parts.sizes.is_none() {
        parts.sizes = Some(sizes);
    }
    if parts.base.engine_version.is_empty() {
        parts.base.engine_version = env!("CARGO_PKG_VERSION").to_owned();
    }
    parts.asr = Some(AsrPart {
        recogniser,
        provider: PROVIDER.to_owned(),
        model,
        align: Arc::new(align),
    });
}

/// Adds the Parakeet models of the configuration to a recogniser, and says in `/healthz` which.
fn with_parakeet(
    recogniser: Recogniser,
    cfg: &EngineConfig,
    components: &mut Components,
    metrics: &Arc<EngineMetrics>,
) -> Recogniser {
    let loaded = match &components.card {
        Some(card) => load_parakeet::load(cfg, card, metrics),
        None => load_parakeet::Loaded {
            models: Vec::new(),
            skipped: vec![
                "Parakeet runs on the CUDA card; this engine runs Whisper on the host".into(),
            ],
        },
    };
    for reason in &loaded.skipped {
        tracing::warn!(%reason, "a Parakeet model is not served");
    }
    let state = if loaded.models.is_empty() {
        "unavailable"
    } else {
        "ready"
    };
    components
        .health
        .insert("parakeet_state".into(), serde_json::json!(state));
    if !loaded.skipped.is_empty() {
        components
            .health
            .insert("parakeet_reason".into(), serde_json::json!(loaded.skipped));
    }
    components
        .loaded_models
        .extend(loaded.models.iter().map(|m| m.engine_id().to_owned()));
    recogniser.with_parakeet(
        loaded.models,
        LidSettings {
            min_confidence: cfg.lid.min_confidence,
            verify_probes: cfg.lid.verify_probes,
        },
    )
}

/// Adds the on-demand Whisper models of the configuration to a recogniser, and says in
/// `/healthz` which are served (`whisper_on_demand`) and why the others are not
/// (`whisper_on_demand_skipped`).
#[cfg(feature = "whisper-cpu")]
fn with_on_demand(
    recogniser: Recogniser,
    ctx: &RouteCtx<'_>,
    components: &mut Components,
) -> Recogniser {
    let loaded = load_on_demand::load(ctx, components.card.as_ref(), &components.served_precision);
    for reason in &loaded.skipped {
        tracing::warn!(%reason, "an on-demand Whisper model is not served");
    }
    let served: Vec<&str> = loaded.models.iter().map(WhisperModel::engine_id).collect();
    components
        .health
        .insert("whisper_on_demand".into(), serde_json::json!(served));
    if !loaded.skipped.is_empty() {
        components.health.insert(
            "whisper_on_demand_skipped".into(),
            serde_json::json!(loaded.skipped),
        );
    }
    recogniser.with_on_demand(loaded.models)
}

fn count(key: &str, v: u32) -> Result<usize, String> {
    usize::try_from(v).map_err(|_| format!("{key} = {v} does not fit in memory"))
}

/// The job pipeline's sizes from the configuration, for an engine whose diarizer did not set
/// them: the pipeline edges, the decode concurrency, and as many jobs recognising at once as
/// the diarizer would take.
///
/// # Errors
///
/// A value that is still pending.
pub(crate) fn sizes(cfg: &EngineConfig) -> Result<PipelineSizes, String> {
    let e = &cfg.pipeline.edges;
    Ok(PipelineSizes {
        head: count("pipeline.edges.fetch_decode", e.fetch_decode)?,
        decode_diar: count("pipeline.edges.decode_diar", e.decode_diar)?,
        diar_post: count("pipeline.edges.diar_post", e.diar_post)?,
        diar_workers: count(
            "models.speakrs-community1.diar.queue_size",
            cfg.models.speakrs_community1.diar.queue_size,
        )?,
        embed_workers: 0,
        ingest_workers: count(
            "decode.concurrency",
            need("decode.concurrency", &cfg.decode.concurrency)?,
        )?,
    })
}

/// The registration `routes::register` calls: loads the recogniser and installs it, or reports
/// why it is not served.
///
/// # Errors
///
/// The real ingest cannot be built (its scratch directory cannot be created).
pub(crate) fn register(ctx: &RouteCtx<'_>, components: &mut Components) -> Result<(), RouteError> {
    let cfg = &ctx.settings.config;
    let loaded = load_from_config(ctx, components.card.clone(), &components.served_precision)
        .and_then(|(recogniser, model, card)| Ok((recogniser, model, card, sizes(cfg)?)));
    match loaded {
        Ok((recogniser, model, card, sizes)) => {
            if components.card.is_none() {
                components.card = card;
            }
            // A verified alignment set that cannot be served is a fault, not a missing option.
            let align =
                crate::align::load_from_config(cfg, components.card.as_ref().map(|c| &c.registry))?;
            align.report_roles(&mut components.roles);
            let recogniser = with_parakeet(recogniser, cfg, components, ctx.metrics);
            #[cfg(feature = "whisper-cpu")]
            let recogniser = with_on_demand(recogniser, ctx, components);
            activate::register(&recogniser, ctx, components);
            components.roles.served_by(
                RoleLabel::JobsAsr,
                recogniser.descriptor().engine_id.as_str(),
            );
            let ingest: Option<Arc<dyn Ingest>> = if components.jobs.ingest.is_some() {
                None
            } else if let Some(media) = &components.media {
                Some(Arc::clone(media) as Arc<dyn Ingest>)
            } else {
                Some(Arc::new(AudioIngest::from_config(
                    cfg,
                    Arc::clone(ctx.metrics),
                )?))
            };
            install(
                components,
                AsrWiring {
                    recogniser: Arc::new(recogniser),
                    model,
                    ingest,
                    sizes,
                    align,
                },
            );
        }
        Err(reason) => {
            let reason = format!("models.{SLOT}: {reason}");
            tracing::error!(%reason, "speech recognition is not served");
            components.roles.missing(RoleLabel::JobsAsr, reason.clone());
            components
                .health
                .insert("asr_state".into(), serde_json::json!("unavailable"));
            components
                .health
                .insert("asr_reason".into(), serde_json::json!(reason));
            let pinned = cfg.models.whisper_large_v3_turbo.residency == Residency::Pinned;
            if pinned && components.not_ready.is_none() {
                components.not_ready = Some(reason);
            }
        }
    }
    Ok(())
}
