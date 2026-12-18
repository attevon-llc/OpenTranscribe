//! The HTTP server: `/healthz`, `/readyz`, `/metrics`, and the routes other modules register
//! (for example the OpenAI-compatible embeddings).
//!
//! - `/healthz` is 200 in every state while the process serves (the v0.7.0 sidecar's guarantee);
//!   its JSON is the version oracle.
//! - `/readyz` is 200 only in `Ready`, 503 otherwise (`not_ready_reason` is the one rule). While
//!   ready, a configured role that cannot serve right now ([`crate::role_health`]) is named in
//!   the body (`ready; degraded roles: text.embed degraded`), and `/readyz?verbose` lists every
//!   role, one `[+]`/`[-]` line each. A degraded role does not make the engine unready: the
//!   other roles keep serving.
//! - `/healthz` carries `roles`: each configured role's `state` (`ready`, `degraded`,
//!   `unavailable`), `reason`, `retryable` and `models`.
//! - `/startupz` is 200 once startup has finished: the engine is ready, draining, or not ready
//!   for a reason a restart does not fix (its models are not provisioned); 503 while it starts.
//! - `/metrics` is the Prometheus text format; `ot_engine_role_state{role,state}` is set at each
//!   scrape.
//! - `/v2`, `/v2/health/live` and `/v2/health/ready` are the Open Inference Protocol's server
//!   metadata and health (`crate::oip::rest`), on the same rules.
//!
//! They map onto the three Kubernetes probes: `startupProbe` on `/startupz` (holds the other two
//! off while models load), `livenessProbe` on `/healthz` (restart only a process that no longer
//! serves), `readinessProbe` on `/readyz` (send traffic only to a ready engine). A not-ready
//! engine whose models are missing has finished starting, so the startup probe passes and the
//! pod is not restarted in a loop that cannot fix it; readiness keeps traffic away and
//! `/healthz` says why.
//!
//! Those are open (no content worth protecting, internal network only). Registered routes
//! take the internal secret when `auth.compat_routes_require_secret` is true.
//! Every request to those three has a timeout (tower-http `TimeoutLayer`, answering 408; a
//! registered route sets its own) and the router a
//! concurrency limit (tower `ConcurrencyLimitLayer`); axum's default 2 MiB body limit applies
//! unless a registered route sets its own.
//!
//! Docs: <https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/>,
//! <https://docs.rs/axum/0.8.9/axum/serve/struct.Serve.html#method.with_graceful_shutdown>,
//! <https://docs.rs/axum/0.8.9/axum/middleware/fn.from_fn_with_state.html>,
//! <https://docs.rs/tower-http/0.7.1/tower_http/timeout/struct.TimeoutLayer.html>.

use std::future::Future;
use std::sync::Arc;
use std::time::Duration;

use axum::Router;
use axum::extract::{RawQuery, Request, State};
use axum::http::{HeaderMap, HeaderName, StatusCode, header};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Json, Response};
use axum::routing::get;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{Class, ReadyState};
use tokio::net::TcpListener;
use tower::limit::ConcurrencyLimitLayer;
use tower_http::timeout::TimeoutLayer;

pub mod openai;
pub mod playback;

use crate::role_health::RoleHealth;
use crate::secret::{AUTHORIZATION, Secret};
use crate::state::Shared;

/// The admission class of a request on any engine HTTP route: `interactive` (the default),
/// `bulk` or `backfill`.
pub(crate) const X_PRIORITY: HeaderName = HeaderName::from_static("x-ot-priority");

/// The admission class a priority value names; none is `interactive`.
///
/// # Errors
///
/// The message of the 400 for any other value.
pub(crate) fn class_of_value(value: Option<&str>) -> Result<Class, String> {
    match value.map(str::to_ascii_lowercase).as_deref() {
        None | Some("interactive") => Ok(Class::Interactive),
        Some("bulk") => Ok(Class::Bulk),
        Some("backfill") => Ok(Class::Backfill),
        Some(other) => Err(format!(
            "x-ot-priority must be interactive, bulk or backfill, not {other:?}"
        )),
    }
}

/// The admission class of a request's [`X_PRIORITY`] header (a value that is not text counts
/// as absent).
///
/// # Errors
///
/// See [`class_of_value`].
pub(crate) fn class_of(headers: &HeaderMap) -> Result<Class, String> {
    class_of_value(headers.get(&X_PRIORITY).and_then(|v| v.to_str().ok()))
}

/// Longest an HTTP request may take.
pub(crate) const REQUEST_TIMEOUT: Duration = Duration::from_secs(30);
/// HTTP requests in flight before new ones wait.
pub(crate) const CONCURRENCY: usize = 256;

fn state_name(s: &ReadyState) -> &'static str {
    match s {
        ReadyState::Starting => "starting",
        ReadyState::Ready => "ready",
        ReadyState::Draining => "draining",
        ReadyState::Faulted(_) => "faulted",
    }
}

async fn healthz(State(s): State<Arc<Shared>>) -> Json<serde_json::Value> {
    let state = s.readiness.state();
    let (major, minor) = ot_engine_proto::CONTRACT_VERSION;
    let mut body = serde_json::json!({
        "status": if degraded(&s.metrics).is_some() { "degraded" } else { "ok" },
        "decode_unreaped_children": s.metrics.decode_unreaped_children.get(),
        "state": state_name(&state),
        "engine_id": s.info.engine_id,
        "engine_version": s.info.engine_version,
        "contract_version": format!("{major}.{minor}"),
        "profile": s.info.profile,
        "config_sha256": s.info.config_sha256,
        "features": s.features.names(),
        "loaded_models": s.loaded_models(),
        "resident_models": s.metrics.resident_models(),
        "vram_leases": crate::vram_table::json(&s.metrics.lease_rows()),
        "roles": RoleHealth::json(&s.roles.report()),
    });
    if let Some(fields) = body.as_object_mut() {
        for (key, value) in &s.health {
            fields.entry(key).or_insert_with(|| value.clone());
        }
    }
    Json(body)
}

/// Why the engine should not be sent work now, or `None` when it is ready: the one rule behind
/// `/readyz`, the Open Inference Protocol's server and model ready, and `grpc.health.v1`.
#[must_use]
pub(crate) fn not_ready_reason(s: &Shared) -> Option<String> {
    let state = s.readiness.state();
    if state == ReadyState::Ready {
        return degraded(&s.metrics);
    }
    let reason = match (&state, &s.not_ready) {
        (ReadyState::Faulted(r), _) | (_, Some(r)) => format!(": {r}"),
        _ => String::new(),
    };
    Some(format!("{}{reason}", state_name(&state)))
}

async fn readyz(State(s): State<Arc<Shared>>, RawQuery(query): RawQuery) -> (StatusCode, String) {
    if let Some(why) = not_ready_reason(&s) {
        return (StatusCode::SERVICE_UNAVAILABLE, why);
    }
    let verbose = query.is_some_and(|q| {
        q.split('&')
            .any(|p| p == "verbose" || p.starts_with("verbose="))
    });
    let reports = s.roles.report();
    let body = if verbose {
        format!("{}readyz check passed\n", RoleHealth::verbose(&reports))
    } else {
        match RoleHealth::summary(&reports) {
            Some(roles) => format!("ready; degraded roles: {roles}"),
            None => state_name(&ReadyState::Ready).to_owned(),
        }
    };
    (StatusCode::OK, body)
}

/// Startup has finished unless the engine is still `Starting` with nothing holding it there.
fn started(state: &ReadyState, held_not_ready: bool) -> bool {
    *state != ReadyState::Starting || held_not_ready
}

async fn startupz(State(s): State<Arc<Shared>>) -> (StatusCode, String) {
    let state = s.readiness.state();
    if started(&state, s.not_ready.is_some()) {
        (StatusCode::OK, "started".to_owned())
    } else {
        (
            StatusCode::SERVICE_UNAVAILABLE,
            state_name(&state).to_owned(),
        )
    }
}

/// Why a serving engine should not be sent work, if it should not: decoder children that
/// ignored SIGTERM still hold their slots (`ot_engine_decode_unreaped_children`), so
/// capacity shrinks until the process is restarted.
#[must_use]
pub(crate) fn degraded(metrics: &EngineMetrics) -> Option<String> {
    let n = metrics.decode_unreaped_children.get();
    (n > 0).then(|| format!("degraded: {n} decoder child(ren) outlived their session"))
}

async fn metrics(State(s): State<Arc<Shared>>) -> Response {
    RoleHealth::export(&s.roles.report(), &s.metrics);
    match s.metrics.render() {
        Ok(text) => ([(header::CONTENT_TYPE, EngineMetrics::CONTENT_TYPE)], text).into_response(),
        Err(e) => {
            tracing::error!(error = %e, "rendering metrics failed");
            StatusCode::INTERNAL_SERVER_ERROR.into_response()
        }
    }
}

/// Refuses a request whose `authorization` header is not `Bearer <secret>` (401).
pub(crate) async fn require_secret(
    State(secret): State<Secret>,
    request: Request,
    next: Next,
) -> Response {
    let header = request.headers().get(AUTHORIZATION).map(|v| v.as_bytes());
    if secret.accepts(header) {
        next.run(request).await
    } else {
        tracing::warn!(
            present = header.is_some(),
            "refused an HTTP call without the internal secret"
        );
        StatusCode::UNAUTHORIZED.into_response()
    }
}

/// The router: the open health and metrics routes, plus `extra` behind the secret when
/// `protect_extra` is set.
pub(crate) fn router(
    shared: Arc<Shared>,
    extra: Router,
    secret: Secret,
    protect_extra: bool,
) -> Router {
    let extra = if protect_extra {
        extra.layer(middleware::from_fn_with_state(secret, require_secret))
    } else {
        extra
    };
    // The timeout covers the server's own routes only: a registered route (a diarization of a
    // long recording) takes as long as its job's deadline, which its handler enforces.
    Router::new()
        .route("/healthz", get(healthz))
        .route("/readyz", get(readyz))
        .route("/startupz", get(startupz))
        .route("/metrics", get(metrics))
        .with_state(Arc::clone(&shared))
        .merge(crate::oip::rest::open_router(shared))
        .layer(TimeoutLayer::with_status_code(
            StatusCode::REQUEST_TIMEOUT,
            REQUEST_TIMEOUT,
        ))
        .merge(extra)
        .layer(ConcurrencyLimitLayer::new(CONCURRENCY))
}

/// Serves `router` until `stop` resolves, then finishes the requests in flight.
///
/// # Errors
///
/// An I/O error from the listener.
pub(crate) async fn serve(
    listener: TcpListener,
    router: Router,
    stop: impl Future<Output = ()> + Send + 'static,
) -> std::io::Result<()> {
    axum::serve(listener, router)
        .with_graceful_shutdown(stop)
        .await
}

#[cfg(test)]
mod tests {
    use ot_engine_core::ReadyState;

    use super::started;

    #[test]
    fn startup_finishes_when_the_engine_leaves_starting_or_is_held_there() {
        assert!(!started(&ReadyState::Starting, false), "still loading");
        assert!(
            started(&ReadyState::Starting, true),
            "models missing: started, not ready"
        );
        assert!(started(&ReadyState::Ready, false));
        assert!(started(&ReadyState::Draining, false));
        assert!(started(&ReadyState::Faulted("x".into()), false));
    }
}
