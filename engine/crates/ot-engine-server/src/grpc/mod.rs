//! The gRPC server: contract v1's `Jobs` and `Admin`, `grpc.health.v1`, the Open Inference
//! Protocol's `inference.GRPCInferenceService` (`crate::oip::grpc`), and the services other lanes
//! register in `routes.rs`, behind the internal secret.
//!
//! Every bound comes from tonic's own builder (tonic 0.14 `transport::Server`): a per-call
//! timeout (it covers the handler up to the response headers, so a long Submit stream is not
//! cut), a per-connection concurrency limit with load shedding (an excess call gets
//! `UNAVAILABLE` at once instead of queueing), a cap on concurrent HTTP/2 streams, HTTP/2
//! keepalive (the liveness of a Submit stream; there is no heartbeat event) and TCP keepalive.
//! Message sizes are set on both directions from `server.max_message_bytes`.

pub mod admin;
pub mod admin_models;
pub mod auth;
pub mod convert;
pub mod embed;
pub mod file_stream;
pub mod jobs;
pub mod media;
pub mod status;
pub mod text;

use std::future::Future;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_proto::inference;
use ot_engine_proto::v1 as pb;
use tokio::net::TcpListener;
use tonic::service::{InterceptorLayer, Routes};
use tonic::transport::Server;
use tonic::transport::server::TcpIncoming;
use tonic_health::server::HealthReporter;

use crate::secret::Secret;
use crate::state::Shared;

/// Longest a handler may take to produce its response (a unary reply, or a stream's headers).
pub(crate) const CALL_TIMEOUT: Duration = Duration::from_secs(30);
/// Calls in flight per connection before load shedding answers `UNAVAILABLE`.
pub(crate) const CONCURRENCY_PER_CONNECTION: usize = 256;
/// HTTP/2 streams per connection.
pub(crate) const MAX_CONCURRENT_STREAMS: u32 = 1024;
/// HTTP/2 PING interval and timeout: how fast a dead peer is noticed on a long stream.
pub(crate) const KEEPALIVE_INTERVAL: Duration = Duration::from_secs(30);
/// See [`KEEPALIVE_INTERVAL`].
pub(crate) const KEEPALIVE_TIMEOUT: Duration = Duration::from_secs(10);
/// TCP keepalive of accepted sockets.
pub(crate) const TCP_KEEPALIVE: Duration = Duration::from_secs(60);

/// What the gRPC server serves.
pub(crate) struct GrpcParts {
    /// Shared state of `Jobs` and `Admin`.
    pub shared: Arc<Shared>,
    /// The internal secret every call must carry.
    pub secret: Secret,
    /// `grpc.health.v1`, whose status follows readiness.
    pub health: tonic_health::pb::health_server::HealthServer<tonic_health::server::HealthService>,
    /// Services other lanes register (`EmbedService`, `MediaService`).
    pub extra: Routes,
    /// `server.max_message_bytes`.
    pub max_message_bytes: usize,
}

impl std::fmt::Debug for GrpcParts {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("GrpcParts")
            .field("max_message_bytes", &self.max_message_bytes)
            .finish_non_exhaustive()
    }
}

/// A health reporter and its service.
#[must_use]
pub(crate) fn health() -> (
    HealthReporter,
    tonic_health::pb::health_server::HealthServer<tonic_health::server::HealthService>,
) {
    let reporter = HealthReporter::new();
    let service = tonic_health::pb::health_server::HealthServer::new(
        tonic_health::server::HealthService::from_health_reporter(reporter.clone()),
    );
    (reporter, service)
}

/// Serves until `stop` resolves, then finishes the calls in flight and returns.
///
/// # Errors
///
/// A transport error from tonic (the listener failed).
pub(crate) async fn serve(
    listener: TcpListener,
    parts: GrpcParts,
    stop: impl Future<Output = ()> + Send,
) -> Result<(), tonic::transport::Error> {
    let n = parts.max_message_bytes;
    let jobs = pb::jobs_service_server::JobsServiceServer::new(jobs::JobsService::new(Arc::clone(
        &parts.shared,
    )))
    .max_decoding_message_size(n)
    .max_encoding_message_size(n);
    let oip = inference::grpc_inference_service_server::GrpcInferenceServiceServer::new(
        crate::oip::grpc::OipService::new(Arc::clone(&parts.shared)),
    )
    .max_decoding_message_size(n)
    .max_encoding_message_size(n);
    let admin =
        pb::admin_service_server::AdminServiceServer::new(admin::AdminService::new(parts.shared))
            .max_decoding_message_size(n)
            .max_encoding_message_size(n);
    let routes = parts
        .extra
        .add_service(parts.health)
        .add_service(jobs)
        .add_service(admin)
        .add_service(oip);
    let incoming = TcpIncoming::from(listener).with_keepalive(Some(TCP_KEEPALIVE));
    let mut server = Server::builder()
        .timeout(CALL_TIMEOUT)
        .concurrency_limit_per_connection(CONCURRENCY_PER_CONNECTION)
        .load_shed(true)
        .max_concurrent_streams(MAX_CONCURRENT_STREAMS)
        .http2_keepalive_interval(Some(KEEPALIVE_INTERVAL))
        .http2_keepalive_timeout(Some(KEEPALIVE_TIMEOUT))
        .layer(InterceptorLayer::new(auth::RequireSecret::new(
            parts.secret,
        )));
    server
        .add_routes(routes)
        .serve_with_incoming_shutdown(incoming, stop)
        .await
}
