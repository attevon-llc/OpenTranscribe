//! `GET /v1/models` and `GET /v1/models/{model}`: the models the engine's OpenAI-compatible
//! routes serve, as OpenAI's model objects. They are the speech recognition models of
//! `/v1/audio/transcriptions` and the embedders of `/v1/embeddings` this process loaded and
//! verified, after `server.roles`: what a client may name in `model` here, nothing it may not.
//! (Which models a deployment offers its users is the backend catalog's decision, upstream of
//! the engine's configuration.)
//!
//! A model object is `{"id", "object": "model", "created", "owned_by"}`; `created` is when this
//! engine started serving it (Unix seconds). An id may hold `/` (Hugging Face ids), so the
//! single-model route takes the rest of the path.
//!
//! Docs: <https://platform.openai.com/docs/api-reference/models>.

use std::sync::Arc;

use axum::Router;
use axum::extract::{Path, State};
use axum::response::Json;
use axum::routing::get;
use serde_json::{Value, json};

use super::errors::Failure;

/// What the routes list.
#[derive(Debug, Clone)]
pub(crate) struct Listed {
    /// Model ids, in the order the registrations served them.
    pub ids: Vec<String>,
    /// When the engine started serving them, Unix seconds.
    pub created: u64,
}

/// The two routes; mounted only when the engine serves an OpenAI-compatible model.
pub(crate) fn router(listed: Listed) -> Router {
    if listed.ids.is_empty() {
        return Router::new();
    }
    Router::new()
        .route("/v1/models", get(list))
        .route("/v1/models/{*id}", get(retrieve))
        .with_state(Arc::new(listed))
}

fn object(id: &str, created: u64) -> Value {
    json!({"id": id, "object": "model", "created": created, "owned_by": "ot-engine"})
}

async fn list(State(l): State<Arc<Listed>>) -> Json<Value> {
    Json(json!({
        "object": "list",
        "data": l.ids.iter().map(|id| object(id, l.created)).collect::<Vec<_>>(),
    }))
}

async fn retrieve(
    State(l): State<Arc<Listed>>,
    Path(id): Path<String>,
) -> Result<Json<Value>, Failure> {
    if l.ids.contains(&id) {
        Ok(Json(object(&id, l.created)))
    } else {
        Err(Failure::model_not_found(&id, &l.ids))
    }
}
