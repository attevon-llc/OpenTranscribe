//! The `Text` service's sentence embedders as protocol models: one model per loaded embedder,
//! named by its model id (the name `POST /v1/embeddings` takes) and versioned by its pinned
//! revision.
//!
//! - input `text`, `BYTES`, any shape: one UTF-8 text per element;
//! - output `embedding`, `FP32`, `[n, dimension]`: one vector per text, in order.
//!
//! A call runs through `TextService::embed`, the function `Text.EmbedText` and `/v1/embeddings`
//! use, so the protocol shares their admission, class queues and batching.

use std::sync::Arc;

use ot_engine_core::{EngineError, FairnessKey};
use ot_engine_text::{Admit, Embedder, Revised, TextError, TextService};

use super::{
    Data, Datatype, ErrorKind, InferError, InferOutput, InferRequest, Model, Tensor, TensorMeta,
};

/// The input tensor name.
pub(crate) const INPUT: &str = "text";
/// The output tensor name.
pub(crate) const OUTPUT: &str = "embedding";

/// One embedder over the service.
pub(crate) struct EmbedModel {
    service: Arc<TextService>,
    embedder: Arc<dyn Embedder>,
}

impl std::fmt::Debug for EmbedModel {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EmbedModel").finish_non_exhaustive()
    }
}

/// A model for every embedder `service` serves.
#[must_use]
pub(crate) fn models(service: &Arc<TextService>) -> Vec<Arc<dyn Model>> {
    service
        .embedders()
        .iter()
        .map(|e| {
            Arc::new(EmbedModel {
                service: Arc::clone(service),
                embedder: Arc::clone(e),
            }) as Arc<dyn Model>
        })
        .collect()
}

/// The protocol error of a `Text` failure.
#[must_use]
pub(crate) fn error(e: TextError) -> InferError {
    let message = e.to_string();
    let (kind, retry_after) = match &e {
        TextError::Engine(EngineError::ResourceExhausted { retry_after, .. }) => {
            (ErrorKind::Busy, Some(*retry_after))
        }
        TextError::Engine(EngineError::Unavailable(_)) => (ErrorKind::Unavailable, None),
        TextError::Engine(EngineError::InvalidArgument(_)) => (ErrorKind::BadRequest, None),
        TextError::ModelNotServed { .. } | TextError::RoleNotServed(_) => {
            (ErrorKind::NotFound, None)
        }
        TextError::Engine(_) => (ErrorKind::Internal, None),
    };
    InferError {
        kind,
        message,
        retry_after,
    }
}

#[tonic::async_trait]
impl Model for EmbedModel {
    fn name(&self) -> &str {
        &self.embedder.model().id
    }

    fn version(&self) -> &str {
        &self.embedder.model().revision
    }

    fn inputs(&self) -> Vec<TensorMeta> {
        vec![TensorMeta {
            name: INPUT,
            datatype: Datatype::Bytes,
            shape: vec![-1],
        }]
    }

    fn outputs(&self) -> Vec<TensorMeta> {
        let width = i64::try_from(self.embedder.info().dimension).unwrap_or(-1);
        vec![TensorMeta {
            name: OUTPUT,
            datatype: Datatype::Fp32,
            shape: vec![-1, width],
        }]
    }

    async fn infer(&self, request: &InferRequest) -> Result<InferOutput, InferError> {
        let Data::Bytes(items) = &request.input(INPUT)?.data else {
            return Err(InferError::bad(format!("input {INPUT:?} must be BYTES")));
        };
        let texts = items
            .iter()
            .map(|b| String::from_utf8(b.clone()))
            .collect::<Result<Vec<_>, _>>()
            .map_err(|_| {
                InferError::bad(format!("input {INPUT:?} holds text that is not UTF-8"))
            })?;
        let admit = Admit {
            class: request.class,
            key: FairnessKey::default(),
        };
        let Revised { items, .. } = self
            .service
            .embed(admit, self.name(), texts)
            .await
            .map_err(error)?;
        let rows = i64::try_from(items.vectors.len()).unwrap_or(i64::MAX);
        let width = i64::try_from(self.embedder.info().dimension).unwrap_or(0);
        let flat: Vec<f32> = items.vectors.into_iter().flatten().collect();
        let tensor = Tensor::new(
            OUTPUT.into(),
            Datatype::Fp32,
            vec![rows, width],
            Data::Fp32(flat),
        )
        .map_err(|e| InferError {
            kind: ErrorKind::Internal,
            message: e,
            retry_after: None,
        })?;
        Ok(InferOutput {
            outputs: vec![tensor],
        })
    }
}
