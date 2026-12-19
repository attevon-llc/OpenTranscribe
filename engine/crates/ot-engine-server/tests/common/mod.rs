//! An in-process engine on loopback ports with a fake job pipeline, and authenticated clients.
//! No GPU, no stack: the same `serve::bind` / `Bound::run` the binary uses.

#![expect(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "test helpers; a failed unwrap is a failed test"
)]
#![expect(
    dead_code,
    reason = "each test file uses a different part of the harness"
)]

use std::net::SocketAddr;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use ot_engine_config::{LoadInputs, MapEnv, load};
use ot_engine_core::dag::Pipeline;
use ot_engine_core::{JobCtx, Readiness, Stage, StageError, StageName};
use ot_engine_proto::v1 as pb;
use ot_engine_server::routes::{Components, RouteCtx, RouteError};
use ot_engine_server::secret::Secret;
use ot_engine_server::serve::{self, Exit};
use ot_engine_server::settings::Settings;
use tokio::sync::{Semaphore, oneshot};
use tonic::service::interceptor::InterceptedService;
use tonic::transport::Channel;

pub(crate) const SECRET: &str = "test-secret-value-0123456789";

/// What the fake stage does, read from `asr.model` of the request: `quick`, `gate`,
/// `sleep:<ms>`, `big:<bytes>`.
pub(crate) struct Fake {
    pub runs: Arc<AtomicUsize>,
    pub gate: Arc<Semaphore>,
}

impl Stage for Fake {
    type In = pb::SubmitRequest;
    type Out = pb::JobResult;

    fn name(&self) -> StageName {
        StageName::Diarization
    }

    async fn run(
        &self,
        _ctx: &JobCtx,
        req: pb::SubmitRequest,
    ) -> Result<pb::JobResult, StageError> {
        self.runs.fetch_add(1, Ordering::SeqCst);
        let cmd = req.asr.map(|a| a.model).unwrap_or_default();
        let mut language = format!("done {}", req.job_id);
        if cmd == "gate" {
            if let Ok(p) = self.gate.acquire().await {
                p.forget();
            }
        } else if let Some(ms) = cmd.strip_prefix("sleep:") {
            tokio::time::sleep(Duration::from_millis(ms.parse().unwrap_or(0))).await;
        } else if let Some(n) = cmd.strip_prefix("big:") {
            language = "x".repeat(n.parse().unwrap_or(0));
        }
        Ok(pb::JobResult {
            language,
            ..Default::default()
        })
    }
}

pub(crate) struct Engine {
    pub http: SocketAddr,
    pub grpc: SocketAddr,
    pub readiness: Readiness,
    pub runs: Arc<AtomicUsize>,
    pub gate: Arc<Semaphore>,
    stop: Option<oneshot::Sender<()>>,
    pub done: tokio::task::JoinHandle<Exit>,
}

pub(crate) fn settings() -> Settings {
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::new([]),
        gpu: None,
    })
    .unwrap();
    let mut s = Settings::from_loaded(&loaded).unwrap();
    s.http_bind = "127.0.0.1:0".parse().unwrap();
    s.grpc_bind = "127.0.0.1:0".parse().unwrap();
    s.drain = Duration::from_secs(2);
    s.result_chunk_bytes = 4096;
    s
}

/// Serves `settings` with the real registration, runs `probe` against its HTTP address and stops
/// the engine again.
pub(crate) async fn serving_registered<T, Fut: Future<Output = T>>(
    settings: Settings,
    probe: impl FnOnce(SocketAddr) -> Fut,
) -> T {
    let secret = Secret::from_bytes(SECRET.as_bytes()).unwrap();
    let bound = serve::bind(settings, secret, ot_engine_server::routes::register)
        .await
        .unwrap();
    let http = bound.http_addr().unwrap();
    let (stop, stopped) = oneshot::channel::<()>();
    let done = tokio::spawn(bound.run(async move {
        let _ = stopped.await;
    }));
    let out = probe(http).await;
    let _ = stop.send(());
    done.await.unwrap();
    out
}

pub(crate) async fn start(settings: Settings) -> Engine {
    start_with(settings, |_| {}).await
}

/// Starts an engine; `extra` may add HTTP routes or features.
pub(crate) async fn start_with(settings: Settings, extra: impl FnOnce(&mut Components)) -> Engine {
    let runs = Arc::new(AtomicUsize::new(0));
    let gate = Arc::new(Semaphore::new(0));
    let fake = Fake {
        runs: Arc::clone(&runs),
        gate: Arc::clone(&gate),
    };
    let register = move |ctx: &RouteCtx<'_>, c: &mut Components| -> Result<(), RouteError> {
        c.job_pipeline = Some(Pipeline::builder(Arc::clone(ctx.metrics), fake, 4, 4).finish(4));
        c.features.push("jobs.diarize");
        extra(c);
        Ok(())
    };
    start_engine(settings, register, runs, gate).await
}

/// Starts an engine whose only registration is `register` (no fake job pipeline).
pub(crate) async fn start_registering(
    settings: Settings,
    register: impl FnOnce(&RouteCtx<'_>, &mut Components) -> Result<(), RouteError>,
) -> Engine {
    let runs = Arc::new(AtomicUsize::new(0));
    let gate = Arc::new(Semaphore::new(0));
    start_engine(settings, register, runs, gate).await
}

async fn start_engine(
    settings: Settings,
    register: impl FnOnce(&RouteCtx<'_>, &mut Components) -> Result<(), RouteError>,
    runs: Arc<AtomicUsize>,
    gate: Arc<Semaphore>,
) -> Engine {
    let secret = Secret::from_bytes(SECRET.as_bytes()).unwrap();
    let bound = serve::bind(settings, secret, register).await.unwrap();
    let http = bound.http_addr().unwrap();
    let grpc = bound.grpc_addr().unwrap();
    let readiness = bound.readiness();
    let (stop, stopped) = oneshot::channel::<()>();
    let done = tokio::spawn(bound.run(async move {
        let _ = stopped.await;
    }));
    // Wait until the servers answer.
    for _ in 0..200 {
        if readiness.is_ready() && tokio::net::TcpStream::connect(grpc).await.is_ok() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    Engine {
        http,
        grpc,
        readiness,
        runs,
        gate,
        stop: Some(stop),
        done,
    }
}

impl Engine {
    /// Sends the shutdown signal.
    pub(crate) fn shutdown(&mut self) {
        if let Some(s) = self.stop.take() {
            let _ = s.send(());
        }
    }

    pub(crate) async fn channel(&self) -> Channel {
        tonic::transport::Endpoint::from_shared(format!("http://{}", self.grpc))
            .unwrap()
            .connect_timeout(Duration::from_secs(5))
            .timeout(Duration::from_secs(30))
            .connect()
            .await
            .unwrap()
    }
}

/// Adds `authorization: Bearer <secret>` to every call.
#[derive(Clone)]
pub(crate) struct Bearer(pub &'static str);

impl tonic::service::Interceptor for Bearer {
    fn call(&mut self, mut req: tonic::Request<()>) -> Result<tonic::Request<()>, tonic::Status> {
        let value = format!("Bearer {}", self.0).parse().unwrap();
        req.metadata_mut().insert("authorization", value);
        Ok(req)
    }
}

pub(crate) type Jobs =
    pb::jobs_service_client::JobsServiceClient<InterceptedService<Channel, Bearer>>;
pub(crate) type Admin =
    pb::admin_service_client::AdminServiceClient<InterceptedService<Channel, Bearer>>;

pub(crate) async fn jobs(engine: &Engine) -> Jobs {
    pb::jobs_service_client::JobsServiceClient::with_interceptor(
        engine.channel().await,
        Bearer(SECRET),
    )
}

pub(crate) async fn admin(engine: &Engine) -> Admin {
    pb::admin_service_client::AdminServiceClient::with_interceptor(
        engine.channel().await,
        Bearer(SECRET),
    )
}

pub(crate) fn request(job_id: &str, cmd: &str) -> pb::SubmitRequest {
    pb::SubmitRequest {
        job_id: job_id.to_owned(),
        file_ref: "0b9a3b44-1b8e-4d0f-a3c4-7a3e9b2f1c55".into(),
        priority: pb::Priority::Bulk.into(),
        declared_duration_s: Some(10.0),
        asr: Some(pb::AsrOptions {
            model: cmd.to_owned(),
            ..Default::default()
        }),
        required_features: vec!["jobs.diarize".into()],
        ..Default::default()
    }
}

pub(crate) fn new_id() -> String {
    uuid::Uuid::new_v4().to_string()
}

/// A stream element that wraps one job event (`SubmitResponse`, `GetResponse`).
pub(crate) trait Wrapped: Send + 'static {
    /// The wrapped event.
    fn into_event(self) -> pb::JobEvent;
}

impl Wrapped for pb::SubmitResponse {
    fn into_event(self) -> pb::JobEvent {
        self.event.expect("response without event")
    }
}

impl Wrapped for pb::GetResponse {
    fn into_event(self) -> pb::JobEvent {
        self.event.expect("response without event")
    }
}

/// Every event of a stream until it ends.
pub(crate) async fn events<T: Wrapped>(
    mut stream: tonic::Streaming<T>,
) -> Vec<pb::job_event::Kind> {
    let mut out = Vec::new();
    while let Some(e) = stream.message().await.unwrap() {
        out.push(e.into_event().kind.expect("event without kind"));
    }
    out
}

/// GET `path` over HTTP/1.1 with optional headers; returns status and body.
pub(crate) async fn http_get(addr: SocketAddr, path: &str, auth: Option<&str>) -> (u16, String) {
    use http_body_util::{BodyExt, Empty};
    use hyper::body::Bytes;
    let stream = tokio::net::TcpStream::connect(addr).await.unwrap();
    let (mut sender, conn) =
        hyper::client::conn::http1::handshake(hyper_util::rt::TokioIo::new(stream))
            .await
            .unwrap();
    tokio::spawn(conn);
    let mut req = hyper::Request::get(path).header("host", addr.to_string());
    if let Some(a) = auth {
        req = req.header("authorization", a);
    }
    let resp = sender
        .send_request(req.body(Empty::<Bytes>::new()).unwrap())
        .await
        .unwrap();
    let status = resp.status().as_u16();
    let body = resp.into_body().collect().await.unwrap().to_bytes();
    (status, String::from_utf8_lossy(&body).into_owned())
}

/// Sends one HTTP/1.1 request with a body and headers (`content-type` among them); returns
/// status, headers and body.
pub(crate) async fn http_send(
    addr: SocketAddr,
    method: &str,
    path: &str,
    body: Vec<u8>,
    headers: &[(&str, &str)],
) -> (u16, hyper::HeaderMap, Vec<u8>) {
    use http_body_util::{BodyExt, Full};
    use hyper::body::Bytes;
    let stream = tokio::net::TcpStream::connect(addr).await.unwrap();
    let (mut sender, conn) =
        hyper::client::conn::http1::handshake(hyper_util::rt::TokioIo::new(stream))
            .await
            .unwrap();
    tokio::spawn(conn);
    let mut req = hyper::Request::builder()
        .method(method)
        .uri(path)
        .header("host", addr.to_string());
    for (k, v) in headers {
        req = req.header(*k, *v);
    }
    let resp = sender
        .send_request(req.body(Full::new(Bytes::from(body))).unwrap())
        .await
        .unwrap();
    let status = resp.status().as_u16();
    let headers = resp.headers().clone();
    let body = resp
        .into_body()
        .collect()
        .await
        .unwrap()
        .to_bytes()
        .to_vec();
    (status, headers, body)
}
