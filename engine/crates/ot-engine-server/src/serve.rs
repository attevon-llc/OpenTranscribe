//! `ot-engine serve`: bind, register, serve, drain.
//!
//! 1. Bind both listeners, build the core (metrics, readiness, admission) and the one CPU
//!    compute pool every CPU model shares, run the registrations of `routes.rs`, start the job
//!    registry, the HTTP and gRPC servers and the task that mirrors readiness into
//!    `grpc.health.v1`; then `Ready`.
//!    With `fleet.advertise_url` set, the engine's fleet registry record
//!    (`registry_record.rs`) is written now and refreshed on its heartbeat.
//! 2. Wait for the shutdown signal (SIGTERM or Ctrl-C) or a tripped fault latch.
//! 3. The fleet record says `draining` first, so the backend routes nothing new here; then
//!    `Draining`: admission answers `UNAVAILABLE`; in-flight jobs run for up to
//!    `shutdown.drain_s`; the rest end with `UNAVAILABLE`. On a fault, every job has already
//!    ended with `UNAVAILABLE`.
//! 4. The servers stop accepting and finish what is in flight (bounded), the registry stops,
//!    the fleet record is deleted.
//! 5. Exit 0, or [`FAULT_EXIT_CODE`] after a fault so the restart policy starts a fresh process.
//!
//! The engine never sends a signal to anything (root `CLAUDE.md`, GPU-wedge rule).
//!
//! Docs: <https://tokio.rs/tokio/topics/shutdown>,
//! <https://docs.rs/tokio/1.54.1/tokio/signal/unix/fn.signal.html>.

use std::future::Future;
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::admission::NoDeviceArena;
use ot_engine_core::metrics::{ConfigInfo, EngineMetrics};
use ot_engine_core::readiness::FAULT_EXIT_CODE;
use ot_engine_core::registry::{JobRegistry, RegistryDeps};
use ot_engine_core::transfer::TransferMeter;
use ot_engine_core::{Admission, Readiness, ReadyState};
use tokio::net::TcpListener;
use tokio_util::sync::CancellationToken;
use tokio_util::task::TaskTracker;
use tonic_health::ServingStatus;
use tonic_health::server::HealthReporter;

use ot_engine_gpu::NvmlSampler;

use crate::http::openai::transcriptions::Facade;
use crate::registry_record::{Advertiser, Identity, RecordStore, RedisRecordStore};
use crate::role_health::RoleHealth;
use crate::routes::{Components, RouteCtx, RouteError};
use crate::secret::Secret;
use crate::settings::Settings;
use crate::state::{EngineInfo, Features, Shared, UnknownFeature};
use crate::{grpc, http};

/// How long the servers get to finish in-flight calls after the drain, and the registry to stop.
pub(crate) const CLOSE_GRACE: Duration = Duration::from_millis(500);

/// Why the engine could not start.
#[derive(Debug, thiserror::Error)]
pub enum ServeError {
    /// A listener could not be bound.
    #[error("cannot listen on {addr}: {source}")]
    Bind {
        /// The address.
        addr: SocketAddr,
        /// The I/O error.
        source: std::io::Error,
    },
    /// The CPU compute pool could not start.
    #[error(transparent)]
    Cpu(#[from] ot_cpu::CpuError),
    /// A registration in `routes.rs` failed.
    #[error("registration failed: {0}")]
    Register(RouteError),
    /// A registration advertised a feature contract v1 does not define.
    #[error(transparent)]
    Feature(#[from] UnknownFeature),
    /// The model descriptors compiled into the binary do not parse.
    #[error(transparent)]
    Catalog(#[from] ot_engine_asr::DescriptorError),
    /// `fleet.advertise_url` is set but the Redis it writes to cannot be configured.
    #[error("fleet registry: {0}")]
    Fleet(String),
}

/// How the process should exit.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Exit {
    /// Drained after a shutdown signal.
    Clean,
    /// Stopped after the fault latch tripped.
    Faulted,
}

impl Exit {
    /// The process exit code.
    #[must_use]
    pub const fn code(self) -> i32 {
        match self {
            Self::Clean => 0,
            Self::Faulted => FAULT_EXIT_CODE,
        }
    }
}

/// A bound, registered engine, ready to [`Bound::run`].
pub struct Bound {
    settings: Settings,
    shared: Arc<Shared>,
    http: TcpListener,
    grpc: TcpListener,
    http_router: axum::Router,
    grpc_extra: tonic::service::Routes,
    secret: Secret,
    sampler: Option<Arc<NvmlSampler>>,
    live: Option<crate::live::LiveMount>,
    fleet: Option<Arc<dyn RecordStore>>,
}

impl std::fmt::Debug for Bound {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Bound").finish_non_exhaustive()
    }
}

async fn listen(addr: SocketAddr) -> Result<TcpListener, ServeError> {
    TcpListener::bind(addr)
        .await
        .map_err(|source| ServeError::Bind { addr, source })
}

/// The HTTP and the gRPC listener.
async fn listeners(settings: &Settings) -> Result<(TcpListener, TcpListener), ServeError> {
    Ok((
        listen(settings.http_bind).await?,
        listen(settings.grpc_bind).await?,
    ))
}

/// The VAD's pools, built before the process lowered its priority when the CLI started it (else
/// now, at this thread's niceness), with their niceness and affinity exported.
fn vad_threads(
    settings: &Settings,
    metrics: &EngineMetrics,
) -> Result<crate::cpu::VadThreads, ot_cpu::CpuError> {
    let threads = match crate::cpu::take_vad_threads() {
        Some(t) => t,
        None => settings.cpu.vad_threads()?,
    };
    metrics.vad_thread_nice.set(i64::from(threads.nice));
    metrics.vad_thread_cpus.set(i64::from(threads.cpus));
    Ok(threads)
}

/// Binds both listeners and runs the registrations.
///
/// # Errors
///
/// [`ServeError`] when a listener cannot be bound or a registration fails.
pub async fn bind(
    settings: Settings,
    secret: Secret,
    register: impl FnOnce(&RouteCtx<'_>, &mut Components) -> Result<(), RouteError>,
) -> Result<Bound, ServeError> {
    let (http_listener, grpc_listener) = listeners(&settings).await?;
    let metrics = Arc::new(EngineMetrics::new(config_info(&settings)));
    let readiness = Readiness::new();
    let admission = Admission::new(
        settings.admission,
        readiness.clone(),
        Arc::new(NoDeviceArena),
        Arc::clone(&metrics),
    );
    // On the thread the process lowered to the budget's niceness, before any model loads, so
    // the pool's threads inherit it and every CPU model registered below shares them.
    let cpu_pool = settings.cpu.pool()?;
    let mut components = Components::default();
    let ctx = RouteCtx {
        settings: &settings,
        metrics: &metrics,
        admission: &admission,
        readiness: &readiness,
        transfer: TransferMeter::new(Arc::clone(&metrics)),
        secret: &secret,
        cpu_pool: &cpu_pool,
        vad_threads: &vad_threads(&settings, &metrics)?,
    };
    register(&ctx, &mut components).map_err(ServeError::Register)?;
    crate::jobs::install(&ctx, &mut components).map_err(ServeError::Register)?;
    crate::live_capacity::announce(&settings.config, &mut components.health);
    crate::provenance::announce(&settings, &mut components.health);
    let live = mount_live(&settings, &metrics, &secret, &admission, &mut components);
    let Components {
        job_pipeline,
        features,
        forgetters,
        grpc: grpc_extra,
        http: http_routes,
        loaded_models,
        health,
        not_ready,
        jobs: _,
        transcription_models,
        embedding_models,
        oip,
        card,
        roles,
        media: _,
        // Taken or borrowed by `mount_live` above.
        live_asr: _,
        live_jti: _,
        speaker_model: _,
        live_diar: _,
        activators,
        served_precision,
    } = components;
    let sampler = nvml_sampler(card.as_ref(), &settings, &metrics);
    let roles = RoleHealth::new(roles, card.map(|c| c.registry));
    let served = served_features(features, job_pipeline.is_some(), live.as_ref());
    let deps = RegistryDeps {
        admission: admission.clone(),
        readiness: readiness.clone(),
        metrics: Arc::clone(&metrics),
        forgetters,
    };
    let jobs = job_pipeline.map(|p| JobRegistry::start(settings.registry.clone(), deps, p));
    let shared = Arc::new(Shared {
        readiness,
        metrics,
        admission,
        jobs,
        features: with_live_features(Features::new(served)?, live.as_ref()),
        info: engine_info(&settings),
        result_chunk_bytes: settings.result_chunk_bytes,
        loaded_models,
        health,
        not_ready,
        oip: crate::oip::Repository::new(oip),
        roles,
        catalog: crate::catalog::CatalogPolicy::new(settings.config.catalog.profile)?,
        live_slots: live.as_ref().map(|m| m.svc.slots.clone()),
        installer: model_installer(&settings, activators, served_precision),
    });
    let http_router = secured_http_routes(
        &shared,
        &settings,
        &secret,
        http_routes,
        [transcription_models, embedding_models],
    )
    .await
    .map_err(ServeError::Register)?;
    let http_router = with_live(http_router, live.as_ref());
    Ok(Bound {
        fleet: fleet_store(&settings)?,
        settings,
        shared,
        http: http_listener,
        grpc: grpc_listener,
        http_router,
        grpc_extra,
        secret,
        sampler,
        live,
    })
}

/// The one tracker the drain waits on: with live on it is the live service's, so open sessions
/// and the end reports they leave behind are waited for with the servers
/// (<https://docs.rs/tokio-util/0.7.20/tokio_util/task/task_tracker/struct.TaskTracker.html>).
fn drain_tracker(live: Option<&crate::live::LiveMount>) -> TaskTracker {
    live.map_or_else(TaskTracker::new, |m| m.svc.tasks.clone())
}

/// `router` with the live route merged when live sessions are configured. Not behind the internal
/// secret: the live token authenticates the browser.
fn with_live(router: axum::Router, live: Option<&crate::live::LiveMount>) -> axum::Router {
    match live {
        Some(m) => router.merge(m.router.clone()),
        None => router,
    }
}

/// The installer of model sets started from the API, over `text.models_dir` (the models root every
/// set is pulled into) and the embedded manifest, with the hooks that serve an installed set now.
fn model_installer(
    settings: &Settings,
    activators: Vec<Arc<dyn crate::models::install::Activate>>,
    served: crate::models::precision::StartedAt,
) -> Option<Arc<crate::models::install::Installer>> {
    let native = &settings.config.models.whisper_large_v3_turbo.native;
    // INT8 Whisper needs the build's INT8 encoder on the CUDA lane (the config's own rule).
    let lane = match native.device {
        ot_engine_config::NativeDevice::Cpu => crate::models::precision::Lane::Cpu,
        ot_engine_config::NativeDevice::Cuda => crate::models::precision::Lane::Cuda {
            int8: cfg!(feature = "int8-whisper"),
        },
    };
    crate::models::install::Installer::from_env(
        std::path::PathBuf::from(&settings.config.text.models_dir),
        native.weights,
    )
    .inspect_err(|e| tracing::warn!(error = %e, "no model set can be installed"))
    .ok()
    .map(|i| {
        Arc::new(
            i.with_activators(activators)
                .with_precision(&native.model, lane)
                .with_served(served),
        )
    })
}

/// The fleet registry's store: Redis at `live.redis_url` when `fleet.advertise_url` is set.
fn fleet_store(settings: &Settings) -> Result<Option<Arc<dyn RecordStore>>, ServeError> {
    if !settings.config.fleet.advertised() {
        return Ok(None);
    }
    let client = crate::live::redis_client(&settings.config.live).map_err(ServeError::Fleet)?;
    Ok(Some(Arc::new(RedisRecordStore::new(client))))
}

/// The live route, mounted on the models the registrations loaded; `None` when no live slot is
/// configured.
fn mount_live(
    settings: &Settings,
    metrics: &Arc<EngineMetrics>,
    secret: &Secret,
    admission: &Admission,
    components: &mut Components,
) -> Option<crate::live::LiveMount> {
    let live = crate::live::mount(
        &settings.config,
        metrics,
        secret,
        crate::live::LiveDeps {
            card: components.card.as_ref(),
            admission,
            sources: &components.live_asr,
            jti: components.live_jti.take(),
            speaker_model: components.speaker_model.take(),
            diar_runner: components.live_diar.take(),
        },
    );
    // A streaming set installed from the model library is served by the activation path the
    // offline models take.
    if let Some(hook) = live
        .as_ref()
        .and_then(crate::live::LiveMount::streaming_hook)
    {
        components.activators.push(hook);
    }
    live
}

/// `features` and, with live mounted, the live ones asked at every read.
fn with_live_features(features: Features, live: Option<&crate::live::LiveMount>) -> Features {
    match live {
        Some(m) => features.with_live(m.feature_source()),
        None => features,
    }
}

/// The features this process advertises: the always-on ones, chunked results when jobs run, what
/// the registrations added, and the live kinds that can open a session.
fn served_features(
    registered: impl IntoIterator<Item = &'static str>,
    runs_jobs: bool,
    live: Option<&crate::live::LiveMount>,
) -> Vec<&'static str> {
    let mut served = vec![
        "admin.capacity",
        "admin.models",
        "jobs.catalog_profile",
        "jobs.forget",
        "jobs.holdings",
    ];
    if runs_jobs {
        served.push("result.chunked");
    }
    served.extend(registered);
    if let Some(m) = live {
        served.extend(m.features());
    }
    served
}

/// The live NVML sampler of the card's registry budget, or none when NVML cannot be read.
fn nvml_sampler(
    card: Option<&crate::gpu_glue::CardLedger>,
    settings: &Settings,
    metrics: &Arc<EngineMetrics>,
) -> Option<Arc<NvmlSampler>> {
    card?
        .sampler(&settings.config, metrics)
        .unwrap_or_else(|e| {
            tracing::warn!(error = %e, "NVML cannot be sampled: the VRAM budget will not follow other processes");
            None
        })
}
/// The models of `GET /v1/models`, served since now.
fn listed(ids: Vec<String>) -> http::openai::models::Listed {
    let created = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_secs());
    http::openai::models::Listed { ids, created }
}

/// The configuration the metrics report this process runs.
fn config_info(settings: &Settings) -> ConfigInfo {
    ConfigInfo {
        profile: settings.profile.clone(),
        config_sha256: settings.config_sha256.clone(),
        engine_version: env!("CARGO_PKG_VERSION").to_owned(),
    }
}

/// This process's identity: a fresh id, the build's version, and the profile and configuration
/// hash it runs.
fn engine_info(settings: &Settings) -> EngineInfo {
    EngineInfo {
        engine_id: uuid::Uuid::new_v4().to_string(),
        engine_version: env!("CARGO_PKG_VERSION"),
        profile: settings.profile.clone(),
        config_sha256: settings.config_sha256.clone(),
    }
}

/// The HTTP routes behind the internal secret, as [`http::router`] places them: the registered
/// routes and the standard-API routes that need the shared state (the Open Inference Protocol's
/// model endpoints, the OpenAI transcription facade, whose upload directory is created here, and
/// `GET /v1/models` over the `[transcription, embedding]` models).
async fn secured_http_routes(
    shared: &Arc<Shared>,
    settings: &Settings,
    secret: &Secret,
    registered: axum::Router,
    [transcription_models, embedding_models]: [Vec<String>; 2],
) -> Result<axum::Router, RouteError> {
    // A hosted engine must not advertise a model it will refuse.
    let offered: Vec<String> = transcription_models
        .iter()
        .filter(|m| shared.catalog.offers(m))
        .cloned()
        .collect();
    let openai_models = [offered.as_slice(), embedding_models.as_slice()].concat();
    let facade = Facade {
        shared: Arc::clone(shared),
        upload_dir: settings.config.openai_upload_dir().into(),
        max_upload_bytes: settings.config.openai.max_upload_bytes,
        models: transcription_models,
    };
    facade.prepare().await?;
    let standard = registered
        .merge(crate::oip::rest::model_router(
            Arc::clone(shared),
            settings.max_message_bytes,
        ))
        .merge(http::openai::transcriptions::router(facade))
        .merge(http::openai::models::router(listed(openai_models)));
    Ok(http::router(
        Arc::clone(shared),
        standard,
        secret.clone(),
        settings.compat_routes_require_secret,
    ))
}

/// How often the degraded check is re-read; readiness itself is mirrored on every change.
const DEGRADED_POLL: Duration = Duration::from_secs(1);

/// Mirrors readiness into `grpc.health.v1` (the overall `""` service and each named one). A
/// ready engine that is degraded (`http::degraded`) reports `NOT_SERVING`, as `/readyz` does.
async fn mirror_health(
    reporter: HealthReporter,
    readiness: Readiness,
    metrics: Arc<EngineMetrics>,
    stop: CancellationToken,
) {
    let mut rx = readiness.subscribe();
    let mut poll = tokio::time::interval(DEGRADED_POLL);
    poll.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    let mut last = None;
    loop {
        let serving =
            *rx.borrow_and_update() == ReadyState::Ready && http::degraded(&metrics).is_none();
        let status = if serving {
            ServingStatus::Serving
        } else {
            ServingStatus::NotServing
        };
        if last != Some(status) {
            for name in ["", "ot_engine.v1.JobsService", "ot_engine.v1.AdminService"] {
                reporter.set_service_status(name, status).await;
            }
            last = Some(status);
        }
        tokio::select! {
            () = stop.cancelled() => return,
            _ = poll.tick() => {}
            r = rx.changed() => if r.is_err() { return },
        }
    }
}

impl Bound {
    /// The HTTP listener's address (useful with port 0).
    ///
    /// # Errors
    ///
    /// The listener's I/O error.
    pub fn http_addr(&self) -> std::io::Result<SocketAddr> {
        self.http.local_addr()
    }

    /// The gRPC listener's address.
    ///
    /// # Errors
    ///
    /// The listener's I/O error.
    pub fn grpc_addr(&self) -> std::io::Result<SocketAddr> {
        self.grpc.local_addr()
    }

    /// Writes the fleet registry record to `store` instead of the configured Redis.
    #[must_use]
    pub fn with_record_store(mut self, store: Arc<dyn RecordStore>) -> Self {
        self.fleet = Some(store);
        self
    }

    /// The engine's readiness (to trip its fault latch from a model runner, or in tests).
    #[must_use]
    pub fn readiness(&self) -> Readiness {
        self.shared.readiness.clone()
    }

    /// Serves until `shutdown` resolves or the fault latch trips, then drains (module docs).
    pub async fn run(self, shutdown: impl Future<Output = ()> + Send) -> Exit {
        let Self {
            settings,
            shared,
            http,
            grpc,
            http_router,
            grpc_extra,
            secret,
            sampler,
            live,
            fleet,
        } = self;
        let advertiser = fleet.map(|store| {
            let port = grpc
                .local_addr()
                .map_or(settings.grpc_bind.port(), |a| a.port());
            let identity = Identity::new(
                &settings.config.fleet,
                &settings.config.live.engine_name,
                port,
            );
            Arc::new(Advertiser::new(store, Arc::clone(&shared), identity))
        });
        let stop = CancellationToken::new();
        let tasks = drain_tracker(live.as_ref());
        if let Some(sampler) = sampler {
            tasks.spawn(sampler.run(stop.clone()));
        }
        let (reporter, health) = grpc::health();
        tasks.spawn(mirror_health(
            reporter,
            shared.readiness.clone(),
            Arc::clone(&shared.metrics),
            stop.clone(),
        ));
        tasks.spawn(log_errors(
            "http",
            http::serve(http, http_router, stop.clone().cancelled_owned()),
        ));
        let parts = grpc::GrpcParts {
            shared: Arc::clone(&shared),
            secret,
            health,
            extra: grpc_extra,
            max_message_bytes: settings.max_message_bytes,
        };
        tasks.spawn(log_errors(
            "grpc",
            grpc::serve(grpc, parts, stop.clone().cancelled_owned()),
        ));
        if let Some(m) = &live {
            m.spawn_background(&tasks, &stop);
        }
        tasks.close();

        if let Some(reason) = &shared.not_ready {
            tracing::error!(%reason, "serving, but not ready: /readyz stays 503");
        } else {
            shared.readiness.set_ready();
            tracing::info!(profile = %settings.profile, "ready");
        }
        // Its own token: the record keeps beating through the drain, so it reads `draining`
        // until the engine is gone instead of vanishing while jobs still finish here.
        let beat_stop = CancellationToken::new();
        let beat = advertiser
            .as_ref()
            .map(|a| tokio::spawn(Arc::clone(a).run(beat_stop.clone())));
        let faulted = tokio::select! {
            () = shutdown => false,
            reason = shared.readiness.faulted() => {
                tracing::error!(%reason, "fault latch tripped; stopping");
                true
            }
        };
        if let Some(a) = &advertiser {
            a.mark_draining().await;
        }
        shared.readiness.start_draining();
        if let Some(m) = &live {
            // Open sessions end `engine_shutdown` now and new handshakes get 503.
            m.svc.shutdown.cancel();
        }
        if let Some(jobs) = &shared.jobs {
            let report = jobs.drain(settings.drain).await;
            tracing::info!(aborted = report.aborted, "drained");
        }
        stop.cancel();
        if tokio::time::timeout(CLOSE_GRACE, tasks.wait())
            .await
            .is_err()
        {
            tracing::warn!("servers still had calls in flight after the close grace");
        }
        if let Some(jobs) = &shared.jobs
            && tokio::time::timeout(CLOSE_GRACE, jobs.shutdown())
                .await
                .is_err()
        {
            tracing::warn!("the job registry did not stop within the close grace");
        }
        withdraw(advertiser.as_deref(), beat, beat_stop).await;
        if faulted { Exit::Faulted } else { Exit::Clean }
    }
}

/// Stops the fleet record's heartbeat, then deletes the record.
async fn withdraw(
    advertiser: Option<&Advertiser>,
    beat: Option<tokio::task::JoinHandle<()>>,
    beat_stop: CancellationToken,
) {
    beat_stop.cancel();
    if let Some(beat) = beat
        && tokio::time::timeout(CLOSE_GRACE * 6, beat).await.is_err()
    {
        tracing::warn!("the fleet heartbeat did not stop within its bound");
    }
    if let Some(a) = advertiser {
        a.withdraw().await;
    }
}

async fn log_errors<E: std::fmt::Display>(
    what: &'static str,
    f: impl Future<Output = Result<(), E>>,
) {
    if let Err(e) = f.await {
        tracing::error!(server = what, error = %e, "server failed");
    }
}

/// Resolves on SIGTERM or Ctrl-C.
pub async fn shutdown_signal() {
    let ctrl_c = async {
        if tokio::signal::ctrl_c().await.is_err() {
            std::future::pending::<()>().await;
        }
    };
    #[cfg(unix)]
    let term = async {
        match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
            Ok(mut s) => {
                s.recv().await;
            }
            Err(_) => std::future::pending::<()>().await,
        }
    };
    #[cfg(not(unix))]
    let term = std::future::pending::<()>();
    tokio::select! {
        () = ctrl_c => tracing::info!("ctrl-c: draining"),
        () = term => tracing::info!("SIGTERM: draining"),
    }
}
