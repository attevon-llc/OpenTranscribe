//! Diarization and `Embed` in the engine server (L1-E): the pipelines built over the model
//! runner and the three ways in: `JobsService.Submit` for diarization-only jobs, the `Embed` RPC, and
//! the v0.7.0 sidecar-compatible HTTP routes.
//!
//! [`install`] takes a running [`RunnerHandle`] (a real speakrs runner in production, the
//! scripted backend in tests) and adds everything to the registration [`Components`].
//! Loading speakrs from the configuration is in [`speakrs`], the gender model (feature
//! `gender`) in `gender`.

mod embedder;
#[cfg(feature = "gender")]
pub mod gender;
mod health;
mod pipelines;
pub mod speakrs;

use std::path::Path;
use std::sync::Arc;

use ot_engine_core::metrics::{EngineMetrics, RoleLabel};
use ot_engine_core::{Admission, Readiness};
use ot_engine_diar::embed::WindowRule;
use ot_engine_diar::{Runner, RunnerHandle, SpeakerGender};
use ot_engine_proto::v1 as pb;

pub use embedder::{EmbedAudio, EmbedIn, EmbedSetup, Embedder};
pub use health::ModelInfo;
pub(crate) use pipelines::diarization_stage;
pub use pipelines::{CompatDiarIn, Diarizer};

use crate::http::compat;
use crate::ingest::Ingest;
use crate::jobs;
use crate::models::provision::{self, State};
use crate::routes::{Components, RouteCtx, RouteError};

/// The model id of the one diarization and embedding model of Wave 1.
pub const MODEL_ID: &str = "speakrs-community1";
/// `Provenance.diarization_provider`.
pub const PROVIDER: &str = "ot-engine/speakrs";
/// The features the diarization wiring serves.
pub const FEATURES: [&str; 3] = ["jobs.diarize", "embed.windows", "embed.quality"];
/// The features served only while a gender model is loaded.
pub const GENDER_FEATURES: [&str; 2] = ["jobs.gender", "embed.gender"];

/// The gender model's name in `loaded_models` (its config table, `models.gender`).
pub const GENDER_MODEL_ID: &str = "gender";

/// Bounds of `Embed`, from `[models.speakrs-community1.embed]`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct EmbedLimits {
    /// Windows in one unit on the runner.
    pub max_windows_per_unit: usize,
    /// Windows in one request.
    pub max_windows_per_request: usize,
}

/// Capacities of the pipelines (the `[pipeline.edges]` of the config, and worker counts).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PipelineSizes {
    /// The pipeline head (`fetch_decode`).
    pub head: usize,
    /// Ingest to diarization (`decode_diar`).
    pub decode_diar: usize,
    /// Diarization to assembly (`diar_post`).
    pub diar_post: usize,
    /// Diarizations that may wait on the runner at once (the runner's own queue orders them).
    pub diar_workers: usize,
    /// Embed requests that may wait on the runner at once.
    pub embed_workers: usize,
    /// Media decodes at once (`decode.concurrency`).
    pub ingest_workers: usize,
}

/// Everything [`install`] needs.
pub struct Wiring {
    /// The runner that owns the loaded models.
    pub runner: RunnerHandle,
    /// The runner thread's owner, kept for the life of the server (dropping it stops the
    /// thread). `None` when the caller keeps the runner itself, as the tests do.
    pub owner: Option<Runner>,
    /// Fetch and decode (L1-D), when one is registered.
    pub ingest: Option<Arc<dyn Ingest>>,
    /// What is loaded, for `/healthz` and provenance.
    pub info: ModelInfo,
    /// How embedding spans are cut.
    pub window_rule: WindowRule,
    /// Bounds of `Embed`.
    pub embed: EmbedLimits,
    /// Pipeline capacities.
    pub sizes: PipelineSizes,
    /// The card and governor speakrs leased from, shared with the models loaded after it.
    pub card: Option<crate::gpu_glue::CardLedger>,
    /// The gender model under the window policy, when one is loaded. `None` serves every request
    /// without genders and advertises neither `jobs.gender` nor `embed.gender`.
    pub gender: Option<SpeakerGender>,
}

/// What the three entry points share.
pub(crate) struct Core {
    pub admission: Admission,
    pub readiness: Readiness,
    pub metrics: Arc<EngineMetrics>,
    pub info: Arc<ModelInfo>,
    pub provenance: pb::Provenance,
    /// Keeps the runner thread alive as long as anything can submit work.
    pub _runner: Option<Runner>,
}

/// Adds diarization jobs, `Embed` and the compatible routes to `components`.
///
/// # Errors
///
/// The wiring cannot fail today; the signature is the registration's.
pub fn install(
    ctx: &RouteCtx<'_>,
    components: &mut Components,
    wiring: Wiring,
) -> Result<(), RouteError> {
    let Wiring {
        runner,
        owner,
        ingest,
        info,
        window_rule,
        embed,
        sizes,
        card,
        gender,
    } = wiring;
    if components.card.is_none() {
        components.card = card;
    }
    components.roles.served(RoleLabel::JobsDiarize);
    components.speaker_model = Some(crate::live_voiceprint::speaker_model(
        &info.caps.model_revision,
    ));
    components.live_diar = Some(runner.clone());
    let info = Arc::new(info);
    let provenance = health::provenance(&info, window_rule, &ctx.settings.config);
    let core = Arc::new(Core {
        admission: ctx.admission.clone(),
        readiness: ctx.readiness.clone(),
        metrics: Arc::clone(ctx.metrics),
        info: Arc::clone(&info),
        provenance,
        _runner: owner,
    });

    let embedder = Arc::new(Embedder::new(
        Arc::clone(&core),
        &runner,
        ingest.clone(),
        EmbedSetup {
            rule: window_rule,
            limits: embed,
            sizes,
            gender: gender.clone(),
        },
    ));
    let diarizer = Arc::new(Diarizer::new(
        Arc::clone(&core),
        &runner,
        ingest.clone(),
        sizes,
        gender.clone(),
    ));

    components.features.extend(FEATURES);
    // `Cluster` is served by the EmbedService registered below.
    components
        .features
        .extend(crate::speakers::cluster::FEATURES);
    if gender.is_some() {
        components.features.extend(GENDER_FEATURES);
    }
    components.jobs.diar = Some(jobs::DiarPart {
        runner: runner.clone(),
        metrics: Arc::clone(ctx.metrics),
        provenance: core.provenance.clone(),
        gender: gender.clone(),
    });
    components.jobs.base = pb::Provenance {
        engine_version: core.provenance.engine_version.clone(),
        kernel_tier: core.provenance.kernel_tier.clone(),
        ..pb::Provenance::default()
    };
    if components.jobs.ingest.is_none() {
        components.jobs.ingest = ingest;
    }
    components.jobs.sizes = Some(sizes);
    components.loaded_models.push(MODEL_ID.to_owned());
    if gender.is_some() {
        components.loaded_models.push(GENDER_MODEL_ID.to_owned());
    }
    components
        .health
        .extend(info.health_fields(&ctx.settings.config, gender.is_some()));
    components.grpc = std::mem::take(&mut components.grpc).add_service(
        crate::grpc::embed::service(Arc::clone(&embedder), ctx.settings.max_message_bytes),
    );
    components.http = std::mem::take(&mut components.http).merge(compat::router(compat::State {
        core,
        diarizer,
        embedder,
    }));
    Ok(())
}

/// The registration `routes::register` calls: loads speakrs from the configuration and installs
/// it. A build without a diarization backend, or a model set that cannot be loaded, leaves the
/// engine serving but not ready, with the reason in `/readyz` and `/healthz`.
///
/// # Errors
///
/// Registration failures other than a model that cannot be made ready.
pub fn register(ctx: &RouteCtx<'_>, components: &mut Components) -> Result<(), RouteError> {
    // Models are only loaded from a set `ot-engine models verify` has hashed against the
    // manifest; anything else is reported with the command that fixes it (plan D2).
    let provisioned = provision::serve_status(
        provision::SERVED_SET,
        "models.speakrs-community1.dir",
        Path::new(&ctx.settings.config.models.speakrs_community1.dir),
    );
    if provisioned.state != State::Verified {
        tracing::error!(state = provisioned.state.as_str(), reason = %provisioned.reason, "the models are not provisioned");
        let mut fields = health::unverified_fields(&provisioned.reason, &ctx.settings.config);
        fields.insert(
            "models_state".into(),
            serde_json::json!(provisioned.state.as_str()),
        );
        components.health.extend(fields);
        components.not_ready = Some(format!(
            "models {}: {}",
            provisioned.state.as_str(),
            provisioned.reason
        ));
        return Ok(());
    }
    match speakrs::load_from_config(ctx, components.media.clone()) {
        Ok(wiring) => install(ctx, components, wiring),
        Err(reason) => {
            tracing::error!(%reason, "the diarization models are not ready");
            components
                .health
                .extend(health::unverified_fields(&reason, &ctx.settings.config));
            components.not_ready = Some(reason);
            Ok(())
        }
    }
}
