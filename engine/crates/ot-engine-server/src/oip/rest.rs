//! The protocol's HTTP/REST endpoints (`required_api.md`, "HTTP/REST"):
//!
//! | Method | Path | Answer |
//! |---|---|---|
//! | GET | `/v2` | server metadata |
//! | GET | `/v2/health/live`, `/v2/health/ready` | 200 true, 400 false, empty body |
//! | GET | `/v2/models/{name}[/versions/{version}]` | model metadata |
//! | GET | `/v2/models/{name}[/versions/{version}]/ready` | 200 true, 400 false |
//! | POST | `/v2/models/{name}[/versions/{version}]/infer` | inference |
//!
//! Errors are `{"error": "<message>"}` with the status of the [`ErrorKind`]; a full queue adds
//! `Retry-After`. Health and server metadata are open, like `/healthz` and `/readyz` (nothing
//! worth protecting); the model endpoints sit behind the internal secret when
//! `auth.compat_routes_require_secret` is set, like every other registered route.
//!
//! A model name may contain `/` (Hugging Face ids do), so the model endpoints are one wildcard
//! route whose tail is read from the right: an optional `/ready` or `/infer`, then an optional
//! `/versions/{version}`, and the rest is the name. A client may send the `/` raw or as `%2F`.

use std::sync::Arc;
use std::time::Duration;

use axum::Router;
use axum::extract::rejection::JsonRejection;
use axum::extract::{DefaultBodyLimit, Path, State};
use axum::http::{HeaderMap, HeaderValue, StatusCode, header};
use axum::response::{IntoResponse, Json, Response};
use axum::routing::get;
use serde::Deserialize;
use serde_json::{Value, json};
use tower_http::timeout::TimeoutLayer;

use super::tensor::{Tensor, data_from_json, data_to_json};
use super::{Datatype, ErrorKind, InferError, InferRequest, Model, PLATFORM, SERVER_NAME};
use crate::http::{class_of, not_ready_reason};
use crate::state::Shared;

/// Longest an inference may take, queue wait included (the gRPC call timeout's value).
const TIMEOUT: Duration = Duration::from_secs(30);

/// The open endpoints: server metadata and health.
pub(crate) fn open_router(shared: Arc<Shared>) -> Router {
    Router::new()
        .route("/v2", get(server_metadata))
        .route("/v2/", get(server_metadata))
        .route("/v2/health/live", get(live))
        .route("/v2/health/ready", get(ready))
        .with_state(shared)
}

/// The model endpoints; `body_limit` is `server.max_message_bytes`, the same bound as gRPC.
pub(crate) fn model_router(shared: Arc<Shared>, body_limit: usize) -> Router {
    Router::new()
        .route("/v2/models/{*tail}", get(model_get).post(model_post))
        .layer(DefaultBodyLimit::max(body_limit))
        .layer(TimeoutLayer::with_status_code(
            StatusCode::REQUEST_TIMEOUT,
            TIMEOUT,
        ))
        .with_state(shared)
}

impl IntoResponse for InferError {
    fn into_response(self) -> Response {
        let status = match self.kind {
            ErrorKind::BadRequest => StatusCode::BAD_REQUEST,
            ErrorKind::NotFound => StatusCode::NOT_FOUND,
            ErrorKind::Busy => StatusCode::TOO_MANY_REQUESTS,
            ErrorKind::Unavailable => StatusCode::SERVICE_UNAVAILABLE,
            ErrorKind::Internal => StatusCode::INTERNAL_SERVER_ERROR,
        };
        let mut resp = (status, Json(json!({"error": self.message}))).into_response();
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

/// A health answer: 200 for true, 400 for false, no body.
const fn health(ok: bool) -> StatusCode {
    if ok {
        StatusCode::OK
    } else {
        StatusCode::BAD_REQUEST
    }
}

async fn server_metadata() -> Json<Value> {
    Json(json!({
        "name": SERVER_NAME,
        "version": env!("CARGO_PKG_VERSION"),
        "extensions": [],
    }))
}

async fn live() -> StatusCode {
    health(true)
}

async fn ready(State(s): State<Arc<Shared>>) -> StatusCode {
    health(not_ready_reason(&s).is_none())
}

/// What a model path asks for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Action {
    /// Model metadata.
    Metadata,
    /// Model ready.
    Ready,
    /// Inference.
    Infer,
}

/// The name, version and action of a model path's tail (after `/v2/models/`).
///
/// # Errors
///
/// An empty name or version.
pub(crate) fn parse_tail(tail: &str) -> Result<(&str, Option<&str>, Action), InferError> {
    let (rest, action) = if let Some(r) = tail.strip_suffix("/ready") {
        (r, Action::Ready)
    } else if let Some(r) = tail.strip_suffix("/infer") {
        (r, Action::Infer)
    } else {
        (tail, Action::Metadata)
    };
    let (name, version) = match rest.rsplit_once("/versions/") {
        Some((n, v)) if !v.is_empty() && !v.contains('/') => (n, Some(v)),
        Some(_) => return Err(InferError::bad(format!("{tail:?} has an empty version"))),
        None => (rest, None),
    };
    if name.is_empty() {
        return Err(InferError::bad("the path names no model"));
    }
    Ok((name, version, action))
}

fn meta_json(t: &super::TensorMeta) -> Value {
    json!({"name": t.name, "datatype": t.datatype.name(), "shape": t.shape})
}

/// The model metadata response of `model`.
#[must_use]
pub(crate) fn model_metadata(model: &dyn Model) -> Value {
    json!({
        "name": model.name(),
        "versions": [model.version()],
        "platform": PLATFORM,
        "inputs": model.inputs().iter().map(meta_json).collect::<Vec<_>>(),
        "outputs": model.outputs().iter().map(meta_json).collect::<Vec<_>>(),
    })
}

async fn model_get(
    State(s): State<Arc<Shared>>,
    Path(tail): Path<String>,
) -> Result<Response, InferError> {
    let (name, version, action) = parse_tail(&tail)?;
    let model = s.oip.get(name, version)?;
    Ok(match action {
        Action::Metadata => Json(model_metadata(model.as_ref())).into_response(),
        Action::Ready => health(not_ready_reason(&s).is_none()).into_response(),
        Action::Infer => StatusCode::METHOD_NOT_ALLOWED.into_response(),
    })
}

/// The inference request body. Unknown fields are refused, as on every engine route.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct RequestBody {
    #[serde(default)]
    id: Option<String>,
    /// Request parameters; none are defined by the protocol and the engine reads none.
    #[serde(default)]
    #[expect(
        dead_code,
        reason = "part of the protocol's request shape; none is read"
    )]
    parameters: Option<Value>,
    inputs: Vec<InputBody>,
    #[serde(default)]
    outputs: Vec<OutputBody>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct InputBody {
    name: String,
    shape: Vec<i64>,
    datatype: String,
    #[serde(default)]
    #[expect(
        dead_code,
        reason = "part of the protocol's tensor shape; none is read"
    )]
    parameters: Option<Value>,
    data: Value,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct OutputBody {
    name: String,
    #[serde(default)]
    #[expect(
        dead_code,
        reason = "part of the protocol's tensor shape; none is read"
    )]
    parameters: Option<Value>,
}

fn input(body: InputBody) -> Result<Tensor, InferError> {
    let datatype = Datatype::parse(&body.datatype)
        .ok_or_else(|| InferError::bad(format!("unknown datatype {:?}", body.datatype)))?;
    let data = data_from_json(datatype, &body.data).map_err(InferError::bad)?;
    Tensor::new(body.name, datatype, body.shape, data).map_err(InferError::bad)
}

async fn model_post(
    State(s): State<Arc<Shared>>,
    Path(tail): Path<String>,
    headers: HeaderMap,
    body: Result<Json<RequestBody>, JsonRejection>,
) -> Result<Json<Value>, InferError> {
    let (name, version, action) = parse_tail(&tail)?;
    if action != Action::Infer {
        return Err(InferError::not_found(format!(
            "POST {tail:?} is not an endpoint"
        )));
    }
    let Json(body) = body.map_err(|r| InferError::bad(r.body_text()))?;
    let request = InferRequest {
        id: body.id,
        inputs: body
            .inputs
            .into_iter()
            .map(input)
            .collect::<Result<_, _>>()?,
        outputs: body.outputs.into_iter().map(|o| o.name).collect(),
        class: class_of(&headers).map_err(InferError::bad)?,
    };
    let model = s.oip.get(name, version)?;
    let out = s.oip.infer(name, version, &request).await?;
    let outputs: Vec<Value> = out
        .outputs
        .iter()
        .map(|t| {
            json!({
                "name": t.name,
                "datatype": t.datatype.name(),
                "shape": t.shape,
                "data": data_to_json(&t.data),
            })
        })
        .collect();
    let mut reply = json!({
        "model_name": model.name(),
        "model_version": model.version(),
        "outputs": outputs,
    });
    if let (Some(id), Some(fields)) = (request.id, reply.as_object_mut()) {
        fields.insert("id".into(), Value::from(id));
    }
    Ok(Json(reply))
}

#[cfg(test)]
mod tests {
    use super::{Action, parse_tail};

    #[test]
    fn a_tail_is_read_from_the_right_so_names_may_hold_slashes() {
        assert_eq!(parse_tail("m").unwrap(), ("m", None, Action::Metadata));
        assert_eq!(parse_tail("m/ready").unwrap(), ("m", None, Action::Ready));
        assert_eq!(
            parse_tail("org/model/versions/abc/infer").unwrap(),
            ("org/model", Some("abc"), Action::Infer)
        );
        assert_eq!(
            parse_tail("org/model/versions/abc").unwrap(),
            ("org/model", Some("abc"), Action::Metadata)
        );
        assert!(parse_tail("/infer").is_err());
        assert!(parse_tail("m/versions//ready").is_err());
    }
}
