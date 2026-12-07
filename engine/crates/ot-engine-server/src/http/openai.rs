//! OpenAI-compatible embeddings on the engine's HTTP listener: `POST /v1/embeddings`, and TEI's
//! `GET /info`, so the backend's `remote` embedding provider
//! (`backend/app/services/embeddings/remote_adapter.py`) points at the engine with no Python
//! change (full-pipeline plan section 3.4; RF-R4 changes only defaults and compose).
//!
//! Shapes:
//! - request: `{"input": "text" | ["text", ...], "model": "<repo id>", "encoding_format":
//!   "float"}` (OpenAI API reference, "Create embeddings"); token-array inputs and `base64` are
//!   refused with 400, `dimensions` is accepted only as the model's own width;
//! - reply: `{"object": "list", "data": [{"object": "embedding", "embedding": [...], "index":
//!   i}], "model": "<repo id>", "usage": {"prompt_tokens": n, "total_tokens": n}}`;
//! - `GET /info`: TEI 1.10.1's `model_id`, `model_sha`, `model_dtype`, `max_input_length`,
//!   `max_client_batch_size` (the fields the provider reads);
//! - errors: OpenAI's `{"error": {"message", "type", "param", "code"}}`; a full queue is 429
//!   with `Retry-After` (the provider's urllib3 `Retry` honours it), a starting or draining
//!   engine 503, a model this engine does not serve 404 `model_not_found`.
//!
//! The admission class comes from `x-ot-priority` (`interactive`, the default, `bulk` or
//! `backfill`), as on the v0.7.0 sidecar-compatible routes. The routes sit behind the internal
//! secret when `auth.compat_routes_require_secret` is set: the provider's
//! `SEARCH_EMBEDDING_REMOTE_API_KEY` is then the engine secret.
//!
//! Docs: <https://platform.openai.com/docs/api-reference/embeddings/create>,
//! <https://huggingface.github.io/text-embeddings-inference/openapi.json>.

use std::sync::Arc;
use std::time::Duration;

use axum::Router;
use axum::extract::rejection::JsonRejection;
use axum::extract::{DefaultBodyLimit, State};
use axum::http::{HeaderMap, HeaderName, HeaderValue, StatusCode, header};
use axum::response::{IntoResponse, Json, Response};
use axum::routing::{get, post};
use ot_engine_core::{Class, EngineError, FairnessKey};
use ot_engine_text::{Admit, MAX_TEXTS, Revised, Role, TextError, TextService};
use serde::Deserialize;
use serde_json::{Value, json};
use tower_http::timeout::TimeoutLayer;

const X_PRIORITY: HeaderName = HeaderName::from_static("x-ot-priority");
/// Longest a request may take, queue wait included (the gRPC call timeout's value).
const TIMEOUT: Duration = Duration::from_secs(30);
/// 64 texts of 2,000 code points of up to 4 bytes, JSON-escaped, fit with room to spare.
const BODY_LIMIT: usize = 4 * 1024 * 1024;

/// `/v1/embeddings` and `/info` over `service`. Mounted only when `text.embed` is served.
pub fn router(service: Arc<TextService>) -> Router {
    if service.embedders().is_empty() {
        return Router::new();
    }
    Router::new()
        .route("/v1/embeddings", post(embeddings))
        .route("/info", get(info))
        .layer(DefaultBodyLimit::max(BODY_LIMIT))
        .layer(TimeoutLayer::with_status_code(
            StatusCode::REQUEST_TIMEOUT,
            TIMEOUT,
        ))
        .with_state(service)
}

/// The OpenAI request body.
#[derive(Debug, Deserialize)]
struct EmbeddingsBody {
    input: Input,
    model: String,
    #[serde(default)]
    encoding_format: Option<String>,
    #[serde(default)]
    dimensions: Option<usize>,
    /// OpenAI's end-user id; accepted and not used.
    #[serde(default)]
    #[expect(
        dead_code,
        reason = "part of the OpenAI request shape; nothing to do with it"
    )]
    user: Option<String>,
}

/// One string or a list of them; token arrays are a parse failure (400).
#[derive(Debug, Deserialize)]
#[serde(untagged)]
enum Input {
    One(String),
    Many(Vec<String>),
}

/// A failed request in OpenAI's error shape.
struct Failure {
    status: StatusCode,
    kind: &'static str,
    code: &'static str,
    message: String,
    retry_after: Option<Duration>,
}

impl Failure {
    fn bad(message: impl Into<String>) -> Self {
        Self {
            status: StatusCode::BAD_REQUEST,
            kind: "invalid_request_error",
            code: "invalid_request",
            message: message.into(),
            retry_after: None,
        }
    }
}

impl From<TextError> for Failure {
    fn from(e: TextError) -> Self {
        let message = e.to_string();
        let (status, kind, code, retry_after) = match &e {
            TextError::Engine(EngineError::ResourceExhausted { retry_after, .. }) => (
                StatusCode::TOO_MANY_REQUESTS,
                "rate_limit_error",
                "queue_full",
                Some(*retry_after),
            ),
            TextError::Engine(EngineError::Unavailable(_)) => (
                StatusCode::SERVICE_UNAVAILABLE,
                "server_error",
                "unavailable",
                Some(Duration::from_secs(1)),
            ),
            TextError::Engine(EngineError::InvalidArgument(_)) => (
                StatusCode::BAD_REQUEST,
                "invalid_request_error",
                "invalid_request",
                None,
            ),
            TextError::ModelNotServed { .. } | TextError::RoleNotServed(_) => (
                StatusCode::NOT_FOUND,
                "invalid_request_error",
                "model_not_found",
                None,
            ),
            TextError::Engine(_) => (
                StatusCode::INTERNAL_SERVER_ERROR,
                "server_error",
                "internal",
                None,
            ),
        };
        Self {
            status,
            kind,
            code,
            message,
            retry_after,
        }
    }
}

impl IntoResponse for Failure {
    fn into_response(self) -> Response {
        let body = json!({"error": {
            "message": self.message,
            "type": self.kind,
            "param": Value::Null,
            "code": self.code,
        }});
        let mut resp = (self.status, Json(body)).into_response();
        if let Some(after) = self.retry_after {
            // Retry-After is whole seconds (RFC 9110 section 10.2.3); round up, at least 1.
            let secs = after.as_secs() + u64::from(after.subsec_nanos() > 0);
            if let Ok(v) = HeaderValue::from_str(&secs.max(1).to_string()) {
                resp.headers_mut().insert(header::RETRY_AFTER, v);
            }
        }
        resp
    }
}

fn class_of(headers: &HeaderMap) -> Result<Class, Failure> {
    match headers
        .get(&X_PRIORITY)
        .and_then(|v| v.to_str().ok())
        .map(str::to_ascii_lowercase)
        .as_deref()
    {
        None | Some("interactive") => Ok(Class::Interactive),
        Some("bulk") => Ok(Class::Bulk),
        Some("backfill") => Ok(Class::Backfill),
        Some(other) => Err(Failure::bad(format!(
            "x-ot-priority must be interactive, bulk or backfill, not {other:?}"
        ))),
    }
}

async fn embeddings(
    State(service): State<Arc<TextService>>,
    headers: HeaderMap,
    body: Result<Json<EmbeddingsBody>, JsonRejection>,
) -> Result<Json<Value>, Failure> {
    let Json(body) = body.map_err(|r| Failure::bad(r.body_text()))?;
    let class = class_of(&headers)?;
    match body.encoding_format.as_deref() {
        None | Some("float") => {}
        Some(other) => {
            return Err(Failure::bad(format!(
                "encoding_format {other:?} is not served; use \"float\""
            )));
        }
    }
    if let Some(width) = body.dimensions {
        let served = service
            .embedders()
            .iter()
            .find(|e| e.model().id == body.model)
            .map(|e| e.info().dimension);
        if served.is_some_and(|d| d != width) {
            return Err(Failure::bad(format!(
                "dimensions {width} is not served; the model is {} wide",
                served.unwrap_or_default()
            )));
        }
    }
    let texts = match body.input {
        Input::One(t) => vec![t],
        Input::Many(v) => v,
    };
    let admit = Admit {
        class,
        key: FairnessKey::default(),
    };
    let Revised { items, .. } = service.embed(admit, &body.model, texts).await?;
    let data: Vec<Value> = items
        .vectors
        .into_iter()
        .enumerate()
        .map(|(index, embedding)| json!({"object": "embedding", "embedding": embedding, "index": index}))
        .collect();
    Ok(Json(json!({
        "object": "list",
        "data": data,
        "model": body.model,
        "usage": {"prompt_tokens": items.prompt_tokens, "total_tokens": items.prompt_tokens},
    })))
}

/// TEI's `GET /info` for the engine's embedding model. With more than one embedder loaded the
/// first is reported; the provider asks one URL per model, so a deployment that serves two
/// embedders exposes them as two engine roles.
async fn info(State(service): State<Arc<TextService>>) -> Result<Json<Value>, Failure> {
    let embedder = service
        .embedders()
        .first()
        .ok_or_else(|| Failure::from(TextError::RoleNotServed(Role::Embed)))?;
    let (model, info) = (embedder.model(), embedder.info());
    Ok(Json(json!({
        "model_id": model.id,
        "model_sha": model.revision,
        "model_dtype": info.dtype,
        "max_input_length": info.max_input_tokens,
        "max_client_batch_size": MAX_TEXTS,
        "version": env!("CARGO_PKG_VERSION"),
    })))
}
