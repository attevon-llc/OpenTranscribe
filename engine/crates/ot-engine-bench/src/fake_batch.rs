//! A fake batch engine for the cell runner's tests: the same command line as `ot-engine serve`,
//! the same listeners, none of the models.
//!
//! - `GET /readyz`, `/healthz`: 200.
//! - `GET /metrics`: counters for what it served, plus the text of the `n`-th entry of
//!   `--scrape-script` (a JSON list of exposition texts) for the `n`-th scrape; the last one
//!   repeats. That is how a test gives the run a histogram that grows between two scrapes.
//! - gRPC `Admin.Capacity`, and `Jobs.Submit` behind the internal secret: the audio length of a
//!   WAV `scratch_path` is the result's `audio_duration_s`; every `--exhaust-every`-th job is
//!   refused with `RESOURCE_EXHAUSTED`; a job takes `--job-ms`.
//! - SIGTERM: stops accepting, prints `drained`, exits 0.

use std::pin::Pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use axum::Router;
use axum::extract::State;
use axum::http::StatusCode;
use axum::routing::get;
use futures_util::Stream;
use ot_engine_proto::v1 as pb;
use tonic::{Request, Response, Status};

/// What the fake serves.
#[derive(Debug, Clone)]
pub struct Fake {
    /// The bearer secret the gRPC calls must carry.
    pub secret: String,
    /// Time each job takes.
    pub job_time: Duration,
    /// Every this-many-th job is refused for capacity (0: never).
    pub exhaust_every: u64,
    /// The scripted tails of `/metrics`.
    pub scrapes: Arc<Vec<String>>,
    counters: Arc<Counters>,
}

#[derive(Debug, Default)]
struct Counters {
    jobs: AtomicU64,
    refused: AtomicU64,
    scrapes: AtomicU64,
    audio_ms: AtomicU64,
}

impl Fake {
    /// A fake with no scripted scrapes and no refusals.
    #[must_use]
    pub fn new(secret: String, job_time: Duration) -> Self {
        Self {
            secret,
            job_time,
            exhaust_every: 0,
            scrapes: Arc::new(Vec::new()),
            counters: Arc::default(),
        }
    }

    /// With the scripted scrape texts.
    #[must_use]
    pub fn with_scrapes(mut self, scrapes: Vec<String>) -> Self {
        self.scrapes = Arc::new(scrapes);
        self
    }

    /// With every `n`-th job refused for capacity.
    #[must_use]
    pub const fn with_exhaust_every(mut self, n: u64) -> Self {
        self.exhaust_every = n;
        self
    }

    fn metrics(&self) -> String {
        let n = self.counters.scrapes.fetch_add(1, Ordering::Relaxed) as usize;
        let mut text = format!(
            "ot_engine_decode_audio_seconds_total {}\n\
             ot_engine_admission_rejections_total{{reason=\"queue_full\"}} {}\n",
            self.counters.audio_ms.load(Ordering::Relaxed) as f64 / 1000.0,
            self.counters.refused.load(Ordering::Relaxed),
        );
        if let Some(tail) = self.scrapes.get(n).or_else(|| self.scrapes.last()) {
            text.push_str(tail);
        }
        text
    }

    /// The HTTP side.
    pub fn http(&self) -> Router {
        Router::new()
            .route("/readyz", get(|| async { StatusCode::OK }))
            .route("/healthz", get(|| async { StatusCode::OK }))
            .route(
                "/metrics",
                get(|State(fake): State<Self>| async move { fake.metrics() }),
            )
            .with_state(self.clone())
    }

    /// The gRPC `Jobs` service.
    #[must_use]
    pub fn jobs(&self) -> pb::jobs_service_server::JobsServiceServer<Self> {
        pb::jobs_service_server::JobsServiceServer::new(self.clone())
    }

    /// The gRPC `Admin` service.
    #[must_use]
    pub fn admin(&self) -> pb::admin_service_server::AdminServiceServer<Self> {
        pb::admin_service_server::AdminServiceServer::new(self.clone())
    }

    fn authorise<T>(&self, request: &Request<T>) -> Result<(), Status> {
        let want = format!("Bearer {}", self.secret.trim());
        match request.metadata().get("authorization").map(|v| v.to_str()) {
            Some(Ok(got)) if got == want => Ok(()),
            _ => Err(Status::unauthenticated("internal secret missing or wrong")),
        }
    }
}

type Submits = Pin<Box<dyn Stream<Item = Result<pb::SubmitResponse, Status>> + Send>>;
type Gets = Pin<Box<dyn Stream<Item = Result<pb::GetResponse, Status>> + Send>>;

fn event(kind: pb::job_event::Kind) -> Result<pb::SubmitResponse, Status> {
    Ok(pb::SubmitResponse {
        event: Some(pb::JobEvent { kind: Some(kind) }),
    })
}

/// Seconds of audio in the WAV the request names.
fn wav_seconds(request: &pb::SubmitRequest) -> Result<f64, String> {
    let path = match request.source.as_ref().and_then(|s| s.location.as_ref()) {
        Some(pb::source::Location::ScratchPath(p)) => p,
        _ => return Err("the fake reads scratch_path sources only".into()),
    };
    let reader = hound::WavReader::open(path).map_err(|e| format!("{path}: {e}"))?;
    Ok(f64::from(reader.duration()) / f64::from(reader.spec().sample_rate))
}

#[tonic::async_trait]
impl pb::jobs_service_server::JobsService for Fake {
    type SubmitStream = Submits;
    type GetStream = Gets;

    async fn submit(
        &self,
        request: Request<pb::SubmitRequest>,
    ) -> Result<Response<Submits>, Status> {
        self.authorise(&request)?;
        let n = self.counters.jobs.fetch_add(1, Ordering::Relaxed) + 1;
        if self.exhaust_every > 0 && n.is_multiple_of(self.exhaust_every) {
            self.counters.refused.fetch_add(1, Ordering::Relaxed);
            return Err(Status::resource_exhausted("queue full"));
        }
        let request = request.into_inner();
        // The engine refuses a job whose reroute policy is left unspecified (`asr/route.rs`).
        if request
            .asr
            .as_ref()
            .is_none_or(|a| a.on_unsupported() == pb::OnUnsupported::Unspecified)
        {
            return Err(Status::invalid_argument(
                "asr.on_unsupported is unspecified",
            ));
        }
        let result = wav_seconds(&request);
        let (counters, delay) = (Arc::clone(&self.counters), self.job_time);
        let tail = futures_util::stream::once(async move {
            tokio::time::sleep(delay).await;
            match result {
                Ok(seconds) => {
                    counters
                        .audio_ms
                        .fetch_add((seconds * 1000.0) as u64, Ordering::Relaxed);
                    event(pb::job_event::Kind::Result(Box::new(pb::JobResult {
                        audio_duration_s: seconds,
                        ..Default::default()
                    })))
                }
                Err(message) => event(pb::job_event::Kind::Error(pb::JobError {
                    code: pb::ErrorCode::InvalidArgument.into(),
                    message,
                    ..Default::default()
                })),
            }
        });
        let accepted = futures_util::stream::once(async {
            event(pb::job_event::Kind::Accepted(pb::Accepted::default()))
        });
        Ok(Response::new(Box::pin(futures_util::StreamExt::chain(
            accepted, tail,
        ))))
    }

    async fn cancel(
        &self,
        request: Request<pb::CancelRequest>,
    ) -> Result<Response<pb::CancelResponse>, Status> {
        self.authorise(&request)?;
        Ok(Response::new(pb::CancelResponse { found: false }))
    }

    async fn get(&self, _request: Request<pb::GetRequest>) -> Result<Response<Gets>, Status> {
        Err(Status::unimplemented("the fake keeps no results"))
    }

    async fn forget(
        &self,
        _request: Request<pb::ForgetRequest>,
    ) -> Result<Response<pb::ForgetResponse>, Status> {
        Err(Status::unimplemented("the fake keeps no results"))
    }

    async fn holdings(
        &self,
        _request: Request<pb::HoldingsRequest>,
    ) -> Result<Response<pb::HoldingsResponse>, Status> {
        Err(Status::unimplemented("the fake keeps no results"))
    }
}

#[tonic::async_trait]
impl pb::admin_service_server::AdminService for Fake {
    async fn capacity(
        &self,
        request: Request<pb::CapacityRequest>,
    ) -> Result<Response<pb::CapacityResponse>, Status> {
        self.authorise(&request)?;
        Ok(Response::new(pb::CapacityResponse {
            features: ["admin.capacity", "jobs.asr", "jobs.diarize"]
                .map(str::to_owned)
                .to_vec(),
            engine_id: "fake".into(),
            engine_version: env!("CARGO_PKG_VERSION").into(),
            ..Default::default()
        }))
    }

    async fn list_model_sets(
        &self,
        _request: Request<pb::ListModelSetsRequest>,
    ) -> Result<Response<pb::ListModelSetsResponse>, Status> {
        Err(Status::unimplemented("the fake installs no model sets"))
    }

    async fn install_model_set(
        &self,
        _request: Request<pb::InstallModelSetRequest>,
    ) -> Result<Response<pb::InstallModelSetResponse>, Status> {
        Err(Status::unimplemented("the fake installs no model sets"))
    }

    async fn cancel_model_install(
        &self,
        _request: Request<pb::CancelModelInstallRequest>,
    ) -> Result<Response<pb::CancelModelInstallResponse>, Status> {
        Err(Status::unimplemented("the fake installs no model sets"))
    }

    async fn uninstall_model_set(
        &self,
        _request: Request<pb::UninstallModelSetRequest>,
    ) -> Result<Response<pb::UninstallModelSetResponse>, Status> {
        Err(Status::unimplemented("the fake installs no model sets"))
    }

    async fn set_model_precision(
        &self,
        _request: Request<pb::SetModelPrecisionRequest>,
    ) -> Result<Response<pb::SetModelPrecisionResponse>, Status> {
        Err(Status::unimplemented("the fake installs no model sets"))
    }
}
