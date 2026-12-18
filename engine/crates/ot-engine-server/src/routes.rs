//! The one place where pipelines, services and routes are registered.
//!
//! A feature that adds a model or a service adds **one line** to [`register`] (diarization
//! jobs, `Embed`, and so on). Everything
//! a registration needs is in [`RouteCtx`]; everything it contributes goes into [`Components`].

use std::sync::Arc;

use ot_engine_config::EngineRole;
use ot_engine_core::dag::Pipeline;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::registry::Forgettable;
use ot_engine_core::transfer::TransferMeter;
use ot_engine_core::{Admission, Readiness};
use ot_engine_proto::v1 as pb;

use crate::settings::Settings;

/// A registration that failed (a model that did not load, a bad value).
pub type RouteError = Box<dyn std::error::Error + Send + Sync>;

/// What a registration may use.
pub struct RouteCtx<'a> {
    /// The server's settings, with the whole effective configuration.
    pub settings: &'a Settings,
    /// The metrics registry (pipelines and model runners report into it).
    pub metrics: &'a Arc<EngineMetrics>,
    /// The admission controller (the `Embed` RPC admits its requests here).
    pub admission: &'a Admission,
    /// Readiness; a model runner trips its fault latch on a sticky device error.
    pub readiness: &'a Readiness,
    /// The transfer meter for every copy site.
    pub transfer: TransferMeter,
    /// The internal secret, for routes that require it whatever
    /// `auth.compat_routes_require_secret` says (playback).
    pub secret: &'a crate::secret::Secret,
    /// The engine's one CPU compute pool: every model that runs on the CPU computes on it.
    pub cpu_pool: &'a Arc<ot_cpu::Compute>,
    /// The VAD's own pools, at the niceness the process started with (`crate::cpu`).
    pub vad_threads: &'a crate::cpu::VadThreads,
}

impl std::fmt::Debug for RouteCtx<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RouteCtx").finish_non_exhaustive()
    }
}

/// What the registrations contribute.
#[derive(Default)]
pub struct Components {
    /// The pipeline `JobsService.Submit` runs. At most one; `None` serves no jobs.
    pub job_pipeline: Option<Pipeline<pb::SubmitRequest, pb::JobResult>>,
    /// Features advertised beyond the server's own (`admin.capacity`, `jobs.forget`, and
    /// `result.chunked` with a job pipeline).
    pub features: Vec<&'static str>,
    /// Holders of per-file data that `JobsService.Forget` must clear.
    pub forgetters: Vec<Arc<dyn Forgettable>>,
    /// Additional gRPC services (`EmbedService`, `MediaService`), behind the internal secret.
    pub grpc: tonic::service::Routes,
    /// Additional HTTP routes, behind the secret when
    /// `auth.compat_routes_require_secret` is set.
    pub http: axum::Router,
    /// Models loaded and ready, for `/healthz` and `AdminService.Capacity`.
    pub loaded_models: Vec<String>,
    /// Fields merged into the `/healthz` body (the v0.7.0 sidecar-compatible fields the backend
    /// client reads). A field the server itself writes is never overwritten.
    pub health: serde_json::Map<String, serde_json::Value>,
    /// Set by a registration whose models could not be made ready: the servers run, `/healthz`
    /// answers 200, and `/readyz` stays 503 with this reason until the process is restarted.
    pub not_ready: Option<String>,
    /// The diarizer's and recogniser's parts of the job pipeline, which `serve::bind` builds
    /// after every registration ([`crate::jobs::install`]).
    pub jobs: crate::jobs::JobParts,
    /// The speech recognition models `POST /v1/audio/transcriptions` serves; the first is the
    /// default (`whisper-1`).
    pub transcription_models: Vec<String>,
    /// The embedders `POST /v1/embeddings` serves, by model id.
    pub embedding_models: Vec<String>,
    /// Models served over the Open Inference Protocol v2 (`crate::oip`), REST and gRPC.
    pub oip: Vec<Arc<dyn crate::oip::Model>>,
    /// The card and its VRAM governor, opened by the first registration that needs them and
    /// shared by every model after it.
    pub card: Option<crate::gpu_glue::CardLedger>,
    /// The media child (decode and the `MediaService` RPCs), built once by [`crate::media::register`]
    /// and shared by every registration that reads a recording.
    pub media: Option<Arc<crate::ingest::audio::AudioIngest>>,
    /// The configured roles and the registry models that serve them (per-role health).
    pub roles: crate::role_health::RoleSet,
    /// The loaded recognisers live sessions re-decode on, one per model family.
    pub live_asr: Vec<crate::live_asr::LiveAsrSource>,
    /// The single-use `jti` store of live tokens. `None` (every production registration) is
    /// Redis at `live.redis_url`; the in-process server tests supply an in-memory one, since no
    /// Redis runs there.
    pub live_jti: Option<Arc<dyn ot_engine_live::auth::JtiStore>>,
    /// The embedding space the loaded diarization model embeds speakers in, set when it is
    /// loaded. Live speaker identification needs it: it refuses voiceprints of another model.
    pub speaker_model: Option<ot_engine_live::voiceprint::source::ModelPin>,
    /// The runner of the loaded diarization models, set with `speaker_model`: live sessions'
    /// online diarization submits its segmentation and embedding calls to it.
    pub live_diar: Option<ot_engine_diar::RunnerHandle>,
    /// The hooks that serve a model set installed from the admin surface without a restart
    /// (`models::install::Activate`), left by the registrations that can take one.
    pub activators: Vec<Arc<dyn crate::models::install::Activate>>,
    /// The storage each native Whisper model was started at, noted by its loader, for the
    /// installer's precision status.
    pub served_precision: crate::models::precision::StartedAt,
}

impl std::fmt::Debug for Components {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Components")
            .field("features", &self.features)
            .field("loaded_models", &self.loaded_models)
            .field("not_ready", &self.not_ready)
            .finish_non_exhaustive()
    }
}

/// The engine's registrations, each only when `server.roles` serves its part: the media child
/// whenever a part that reads recordings is served; speakrs diarization and `Embed`; native
/// Whisper speech recognition and its alignment models; the `Text` service by role; the
/// `MediaService` RPCs, which share the alignment models; and last on-demand HLS playback,
/// which leases the card an earlier registration opened. A part that is not served loads no model,
/// so it neither holds VRAM nor keeps `/readyz` at 503.
///
/// # Errors
///
/// The first registration that fails.
pub fn register(ctx: &RouteCtx<'_>, components: &mut Components) -> Result<(), RouteError> {
    let roles = &ctx.settings.config.server.roles;
    let diarization = EngineRole::Diarization.served_by(roles);
    let asr = EngineRole::Asr.served_by(roles);
    // A text-only engine reads no recording, so it neither needs nor verifies ffmpeg.
    if diarization || asr {
        crate::media::register(ctx, components)?;
    }
    if diarization {
        crate::diar::register(ctx, components)?;
    }
    if asr {
        crate::asr::register(ctx, components)?;
    }
    if EngineRole::Text.served_by(roles) {
        crate::text::register(ctx, components)?;
    }
    if diarization || asr {
        crate::media::register_service(ctx, components)?;
        crate::playback::register(ctx, components);
    }
    Ok(())
}
