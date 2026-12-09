//! OpenAI's error object, shared by every OpenAI-compatible route:
//! `{"error": {"message", "type", "param", "code"}}` with the HTTP status of the failure, and
//! `Retry-After` on a full queue (429) or an engine that is not ready (503).
//!
//! Docs: <https://platform.openai.com/docs/guides/error-codes>,
//! <https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3>.

use std::time::Duration;

use axum::http::{HeaderValue, StatusCode, header};
use axum::response::{IntoResponse, Json, Response};
use ot_engine_core::{EngineError, RejectReason};
use ot_engine_text::TextError;
use serde_json::{Value, json};

use crate::catalog::NotOffered;

/// A failed request in OpenAI's error shape.
#[derive(Debug)]
pub struct Failure {
    status: StatusCode,
    kind: &'static str,
    code: &'static str,
    param: Option<String>,
    message: String,
    retry_after: Option<Duration>,
}

impl Failure {
    /// A malformed request (400 `invalid_request_error`).
    #[must_use]
    pub fn bad(message: impl Into<String>) -> Self {
        Self {
            status: StatusCode::BAD_REQUEST,
            kind: "invalid_request_error",
            code: "invalid_request",
            param: None,
            message: message.into(),
            retry_after: None,
        }
    }

    /// A malformed field `param`; the message names it.
    #[must_use]
    pub fn param(param: &str, problem: &str) -> Self {
        Self {
            param: Some(param.to_owned()),
            ..Self::bad(format!("{param}: {problem}"))
        }
    }

    /// A request over a size limit (413).
    #[must_use]
    pub fn too_large(message: impl Into<String>) -> Self {
        Self {
            status: StatusCode::PAYLOAD_TOO_LARGE,
            code: "file_too_large",
            param: Some("file".into()),
            ..Self::bad(message)
        }
    }

    /// A model this engine does not serve (404 `model_not_found`).
    #[must_use]
    pub fn model_not_found(requested: &str, served: &[String]) -> Self {
        Self {
            status: StatusCode::NOT_FOUND,
            code: "model_not_found",
            param: Some("model".into()),
            ..Self::bad(format!(
                "model {requested:?} is not served by this engine; it serves {served:?}"
            ))
        }
    }

    /// A model the catalog profile does not offer (403 `model_not_offered`).
    #[must_use]
    pub fn model_not_offered(refused: &NotOffered) -> Self {
        Self {
            status: StatusCode::FORBIDDEN,
            code: "model_not_offered",
            param: Some("model".into()),
            ..Self::bad(refused.to_string())
        }
    }

    /// A failure of the server itself (500).
    #[must_use]
    pub fn internal(message: impl Into<String>) -> Self {
        Self {
            status: StatusCode::INTERNAL_SERVER_ERROR,
            kind: "server_error",
            code: "internal",
            ..Self::bad(message)
        }
    }

    /// The message (for tests and logs).
    #[must_use]
    pub fn message(&self) -> &str {
        &self.message
    }
}

impl From<EngineError> for Failure {
    fn from(e: EngineError) -> Self {
        let message = e.to_string();
        let (status, kind, code, retry_after) = match &e {
            EngineError::ResourceExhausted {
                reason: RejectReason::DeviceBytes,
                retry_after,
            } => (
                StatusCode::SERVICE_UNAVAILABLE,
                "server_error",
                "model_loading",
                Some(*retry_after),
            ),
            EngineError::ResourceExhausted { retry_after, .. } => (
                StatusCode::TOO_MANY_REQUESTS,
                "rate_limit_error",
                "queue_full",
                Some(*retry_after),
            ),
            EngineError::Unavailable(_) => (
                StatusCode::SERVICE_UNAVAILABLE,
                "server_error",
                "unavailable",
                Some(Duration::from_secs(1)),
            ),
            EngineError::InvalidArgument(_) | EngineError::FailedPrecondition(_) => (
                StatusCode::BAD_REQUEST,
                "invalid_request_error",
                "invalid_request",
                None,
            ),
            // The model can never be held on this card: no retry helps (no `Retry-After`, a
            // 4xx the OpenAI clients do not retry); a smaller model or a bigger budget does.
            EngineError::ExceedsVramBudget(_) => (
                StatusCode::BAD_REQUEST,
                "invalid_request_error",
                "exceeds_vram_budget",
                None,
            ),
            EngineError::DeadlineExceeded => (
                StatusCode::GATEWAY_TIMEOUT,
                "server_error",
                "deadline_exceeded",
                None,
            ),
            EngineError::Cancelled | EngineError::Internal(_) => (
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
            param: None,
            message,
            retry_after,
        }
    }
}

impl From<TextError> for Failure {
    fn from(e: TextError) -> Self {
        match e {
            TextError::Engine(inner) => inner.into(),
            TextError::ModelNotServed { .. } | TextError::RoleNotServed(_) => Self {
                status: StatusCode::NOT_FOUND,
                code: "model_not_found",
                ..Self::bad(e.to_string())
            },
        }
    }
}

impl IntoResponse for Failure {
    fn into_response(self) -> Response {
        let body = json!({"error": {
            "message": self.message,
            "type": self.kind,
            "param": self.param.map_or(Value::Null, Value::from),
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

#[cfg(test)]
mod tests {
    use super::*;

    fn answer(e: EngineError) -> Response {
        Failure::from(TextError::Engine(e)).into_response()
    }

    fn retry_after(r: &Response) -> Option<&str> {
        r.headers()
            .get(header::RETRY_AFTER)
            .and_then(|v| v.to_str().ok())
    }

    /// An embedder that cannot get device memory for its load is a retryable 503 with
    /// `Retry-After` (the model is not available yet), not a 429 "queue full", which tells the
    /// client it sent too much.
    #[test]
    fn a_model_waiting_for_device_memory_is_a_503_with_retry_after() {
        let r = answer(EngineError::ResourceExhausted {
            reason: RejectReason::DeviceBytes,
            retry_after: Duration::from_millis(6_500),
        });
        assert_eq!(r.status(), StatusCode::SERVICE_UNAVAILABLE);
        assert_eq!(retry_after(&r), Some("7"));
    }

    #[test]
    fn a_full_queue_stays_a_429_with_retry_after() {
        let r = answer(EngineError::ResourceExhausted {
            reason: RejectReason::QueueFull,
            retry_after: Duration::from_secs(2),
        });
        assert_eq!(r.status(), StatusCode::TOO_MANY_REQUESTS);
        assert_eq!(retry_after(&r), Some("2"));
    }

    #[test]
    fn an_unavailable_model_is_a_503_with_retry_after() {
        let r = answer(EngineError::Unavailable("loading".into()));
        assert_eq!(r.status(), StatusCode::SERVICE_UNAVAILABLE);
        assert_eq!(retry_after(&r), Some("1"));
    }
}
