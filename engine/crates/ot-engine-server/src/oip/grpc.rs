//! `inference.GRPCInferenceService` (`grpc_predict_v2.proto`) on the engine's gRPC listener,
//! behind the internal secret like every service there. Errors are `google.rpc.Status` codes:
//! `INVALID_ARGUMENT`, `NOT_FOUND`, `RESOURCE_EXHAUSTED` (with the retry delay in a `RetryInfo`
//! detail), `UNAVAILABLE`, `INTERNAL`.
//!
//! An input's elements come from its typed `contents` or, when the request uses them, from
//! `raw_input_contents` (one buffer per input, in order); the protocol forbids mixing the two
//! within a request. Outputs are returned as typed `contents`, which every client reads.

use std::sync::Arc;

use ot_engine_proto::inference as pb;
use tonic::{Code, Request, Response, Status};
use tonic_types::{ErrorDetails, StatusExt};

use super::tensor::{Tensor, data_from_contents, data_from_raw, data_to_contents};
use super::{Datatype, ErrorKind, InferError, InferRequest, SERVER_NAME};
use crate::http::{X_PRIORITY, class_of_value, not_ready_reason};
use crate::state::Shared;

/// The service over the shared state.
#[derive(Clone)]
pub(crate) struct OipService {
    shared: Arc<Shared>,
}

impl std::fmt::Debug for OipService {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("OipService").finish_non_exhaustive()
    }
}

impl OipService {
    /// The service over `shared`.
    #[must_use]
    pub(crate) const fn new(shared: Arc<Shared>) -> Self {
        Self { shared }
    }

    fn ready(&self) -> bool {
        not_ready_reason(&self.shared).is_none()
    }
}

/// The gRPC status of an [`InferError`].
#[must_use]
pub(crate) fn status(e: &InferError) -> Status {
    let code = match e.kind {
        ErrorKind::BadRequest => Code::InvalidArgument,
        ErrorKind::NotFound => Code::NotFound,
        ErrorKind::Busy => Code::ResourceExhausted,
        ErrorKind::Unavailable => Code::Unavailable,
        ErrorKind::Internal => Code::Internal,
    };
    match e.retry_after {
        Some(after) => {
            Status::with_error_details(code, &e.message, ErrorDetails::with_retry_info(Some(after)))
        }
        None => Status::new(code, &e.message),
    }
}

fn shape_meta(t: &super::TensorMeta) -> pb::model_metadata_response::TensorMetadata {
    pb::model_metadata_response::TensorMetadata {
        name: t.name.to_owned(),
        datatype: t.datatype.name().to_owned(),
        shape: t.shape.clone(),
    }
}

/// The inputs of a request, from typed contents or from the raw buffers.
///
/// # Errors
///
/// `InferError::bad` for an unknown type, contents mixed with raw buffers, a raw buffer count
/// that is not one per input, or elements that do not match a shape.
pub(crate) fn inputs(
    tensors: Vec<pb::model_infer_request::InferInputTensor>,
    raw: Vec<Vec<u8>>,
) -> Result<Vec<Tensor>, InferError> {
    if !raw.is_empty() {
        if raw.len() != tensors.len() {
            return Err(InferError::bad(format!(
                "{} raw_input_contents for {} inputs",
                raw.len(),
                tensors.len()
            )));
        }
        if tensors.iter().any(|t| t.contents.is_some()) {
            return Err(InferError::bad(
                "an input has contents while raw_input_contents is used",
            ));
        }
    }
    let mut raw = raw.into_iter();
    tensors
        .into_iter()
        .map(|t| {
            let datatype = Datatype::parse(&t.datatype)
                .ok_or_else(|| InferError::bad(format!("unknown datatype {:?}", t.datatype)))?;
            let data = match (raw.next(), t.contents) {
                (Some(buffer), _) => data_from_raw(datatype, &buffer),
                (None, contents) => data_from_contents(datatype, contents.unwrap_or_default()),
            }
            .map_err(InferError::bad)?;
            Tensor::new(t.name, datatype, t.shape, data).map_err(InferError::bad)
        })
        .collect()
}

#[tonic::async_trait]
impl pb::grpc_inference_service_server::GrpcInferenceService for OipService {
    async fn server_live(
        &self,
        _request: Request<pb::ServerLiveRequest>,
    ) -> Result<Response<pb::ServerLiveResponse>, Status> {
        Ok(Response::new(pb::ServerLiveResponse { live: true }))
    }

    async fn server_ready(
        &self,
        _request: Request<pb::ServerReadyRequest>,
    ) -> Result<Response<pb::ServerReadyResponse>, Status> {
        Ok(Response::new(pb::ServerReadyResponse {
            ready: self.ready(),
        }))
    }

    async fn model_ready(
        &self,
        request: Request<pb::ModelReadyRequest>,
    ) -> Result<Response<pb::ModelReadyResponse>, Status> {
        let r = request.into_inner();
        self.shared
            .oip
            .get(&r.name, Some(&r.version))
            .map_err(|e| status(&e))?;
        Ok(Response::new(pb::ModelReadyResponse {
            ready: self.ready(),
        }))
    }

    async fn server_metadata(
        &self,
        _request: Request<pb::ServerMetadataRequest>,
    ) -> Result<Response<pb::ServerMetadataResponse>, Status> {
        Ok(Response::new(pb::ServerMetadataResponse {
            name: SERVER_NAME.to_owned(),
            version: env!("CARGO_PKG_VERSION").to_owned(),
            extensions: Vec::new(),
        }))
    }

    async fn model_metadata(
        &self,
        request: Request<pb::ModelMetadataRequest>,
    ) -> Result<Response<pb::ModelMetadataResponse>, Status> {
        let r = request.into_inner();
        let model = self
            .shared
            .oip
            .get(&r.name, Some(&r.version))
            .map_err(|e| status(&e))?;
        Ok(Response::new(pb::ModelMetadataResponse {
            name: model.name().to_owned(),
            versions: vec![model.version().to_owned()],
            platform: super::PLATFORM.to_owned(),
            inputs: model.inputs().iter().map(shape_meta).collect(),
            outputs: model.outputs().iter().map(shape_meta).collect(),
        }))
    }

    async fn model_infer(
        &self,
        request: Request<pb::ModelInferRequest>,
    ) -> Result<Response<pb::ModelInferResponse>, Status> {
        let class = class_of_value(
            request
                .metadata()
                .get(X_PRIORITY.as_str())
                .and_then(|v| v.to_str().ok()),
        )
        .map_err(|e| status(&InferError::bad(e)))?;
        let r = request.into_inner();
        let infer = InferRequest {
            id: (!r.id.is_empty()).then_some(r.id),
            inputs: inputs(r.inputs, r.raw_input_contents).map_err(|e| status(&e))?,
            outputs: r.outputs.into_iter().map(|o| o.name).collect(),
            class,
        };
        let version = Some(r.model_version.as_str());
        let model = self
            .shared
            .oip
            .get(&r.model_name, version)
            .map_err(|e| status(&e))?;
        let out = self
            .shared
            .oip
            .infer(&r.model_name, version, &infer)
            .await
            .map_err(|e| status(&e))?;
        Ok(Response::new(pb::ModelInferResponse {
            model_name: model.name().to_owned(),
            model_version: model.version().to_owned(),
            id: infer.id.unwrap_or_default(),
            parameters: std::collections::HashMap::new(),
            outputs: out
                .outputs
                .iter()
                .map(|t| pb::model_infer_response::InferOutputTensor {
                    name: t.name.clone(),
                    datatype: t.datatype.name().to_owned(),
                    shape: t.shape.clone(),
                    parameters: std::collections::HashMap::new(),
                    contents: Some(data_to_contents(t.datatype, &t.data)),
                })
                .collect(),
            raw_output_contents: Vec::new(),
        }))
    }
}

#[cfg(test)]
mod tests {
    use ot_engine_proto::inference as pb;

    use super::inputs;
    use crate::oip::Data;

    fn tensor(datatype: &str, shape: Vec<i64>) -> pb::model_infer_request::InferInputTensor {
        pb::model_infer_request::InferInputTensor {
            name: "text".into(),
            datatype: datatype.into(),
            shape,
            ..Default::default()
        }
    }

    #[test]
    fn raw_buffers_are_one_per_input_and_never_mixed_with_contents() {
        let mut raw = Vec::new();
        raw.extend_from_slice(&2_u32.to_le_bytes());
        raw.extend_from_slice(b"hi");
        let got = inputs(vec![tensor("BYTES", vec![1])], vec![raw.clone()]).unwrap();
        assert_eq!(got[0].data, Data::Bytes(vec![b"hi".to_vec()]));
        assert!(
            inputs(
                vec![tensor("BYTES", vec![1])],
                vec![raw.clone(), raw.clone()]
            )
            .is_err()
        );
        let mut mixed = tensor("BYTES", vec![1]);
        mixed.contents = Some(pb::InferTensorContents::default());
        assert!(inputs(vec![mixed], vec![raw]).is_err());
    }

    #[test]
    fn typed_contents_must_fill_the_shape() {
        let mut t = tensor("BYTES", vec![2]);
        t.contents = Some(pb::InferTensorContents {
            bytes_contents: vec![b"a".to_vec()],
            ..Default::default()
        });
        let e = inputs(vec![t], Vec::new()).unwrap_err();
        assert!(e.message.contains("needs 2 elements"), "{}", e.message);
        assert!(inputs(vec![tensor("STRING", vec![0])], Vec::new()).is_err());
    }
}
