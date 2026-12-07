//! KServe's Open Inference Protocol v2 (the Triton / KServe "V2" data plane) on both listeners:
//! [`rest`] on the HTTP one, [`grpc`] (`inference.GRPCInferenceService`) on the gRPC one. One
//! [`Repository`] of [`Model`]s answers both, so the two transports cannot disagree.
//!
//! - Health: server live (the process serves), server ready (`/readyz`'s rule), model ready
//!   (server ready and the model registered).
//! - Metadata: the server's name, version and extensions (none: the engine implements the core
//!   protocol only); per model its name, versions (the pinned revision, the one version it has),
//!   platform and tensor metadata.
//! - Inference: a model decodes its named input tensors, runs through the same service functions
//!   as the engine's own contract (admission, class queues, batching), and returns its outputs.
//!
//! Which models are listed is decided by the registrations in `routes.rs`: each adds the models
//! of the role it serves to [`crate::routes::Components::oip`].
//!
//! Docs: <https://github.com/kserve/kserve/blob/master/docs/predict-api/v2/required_api.md>,
//! <https://github.com/kserve/kserve/blob/master/docs/predict-api/v2/grpc_predict_v2.proto>,
//! <https://kserve.github.io/website/latest/modelserving/data_plane/v2_protocol/>.

pub mod embed;
pub mod grpc;
pub mod rest;
pub mod tensor;

use std::collections::BTreeMap;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::Class;

pub use tensor::{Data, Datatype, Tensor};

/// The server name reported by server metadata.
pub const SERVER_NAME: &str = "ot-engine";

/// The platform reported for the engine's own models. The specification lists frameworks as
/// `<project>_<format>` and says the value is information only.
pub const PLATFORM: &str = "ot-engine_native";

/// A tensor a model takes or returns, as model metadata describes it (`-1` is a variable
/// dimension).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TensorMeta {
    /// The tensor name.
    pub name: &'static str,
    /// Its element type.
    pub datatype: Datatype,
    /// Its shape.
    pub shape: Vec<i64>,
}

/// An inference request, decoded from either transport.
#[derive(Debug, Clone, PartialEq)]
pub struct InferRequest {
    /// The caller's request id, echoed in the response.
    pub id: Option<String>,
    /// The input tensors.
    pub inputs: Vec<Tensor>,
    /// The outputs asked for; empty asks for all of them.
    pub outputs: Vec<String>,
    /// The admission class (`x-ot-priority`, as on every other engine route).
    pub class: Class,
}

impl InferRequest {
    /// The input called `name`.
    ///
    /// # Errors
    ///
    /// [`InferError::bad`] when the request has no such input.
    pub fn input(&self, name: &str) -> Result<&Tensor, InferError> {
        self.inputs
            .iter()
            .find(|t| t.name == name)
            .ok_or_else(|| InferError::bad(format!("the request has no input {name:?}")))
    }
}

/// What a model returned.
#[derive(Debug, Clone, PartialEq)]
pub struct InferOutput {
    /// The output tensors, in the model's order.
    pub outputs: Vec<Tensor>,
}

/// Why a request failed, with the status each transport reports it as.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct InferError {
    /// The kind of failure.
    pub kind: ErrorKind,
    /// A message for the caller (never request content).
    pub message: String,
    /// When to try again, for a full queue or an engine that is not ready.
    pub retry_after: Option<Duration>,
}

/// The kinds of failure, each one HTTP status and one gRPC code.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ErrorKind {
    /// A malformed request: 400, `INVALID_ARGUMENT`.
    BadRequest,
    /// No such model or version: 404, `NOT_FOUND`.
    NotFound,
    /// The queue is full: 429, `RESOURCE_EXHAUSTED`.
    Busy,
    /// The engine or the model is not ready: 503, `UNAVAILABLE`.
    Unavailable,
    /// Anything else: 500, `INTERNAL`.
    Internal,
}

impl InferError {
    /// A malformed request.
    #[must_use]
    pub fn bad(message: impl Into<String>) -> Self {
        Self {
            kind: ErrorKind::BadRequest,
            message: message.into(),
            retry_after: None,
        }
    }

    /// No such model or version.
    #[must_use]
    pub fn not_found(message: impl Into<String>) -> Self {
        Self {
            kind: ErrorKind::NotFound,
            message: message.into(),
            retry_after: None,
        }
    }
}

/// A model served over the protocol.
#[tonic::async_trait]
pub trait Model: Send + Sync + 'static {
    /// The model name requests use (case-sensitive).
    fn name(&self) -> &str;
    /// The one version this engine serves: the pinned revision.
    fn version(&self) -> &str;
    /// The inputs it takes.
    fn inputs(&self) -> Vec<TensorMeta>;
    /// The outputs it returns.
    fn outputs(&self) -> Vec<TensorMeta>;
    /// Runs one request.
    ///
    /// # Errors
    ///
    /// [`InferError`] for a request it cannot serve.
    async fn infer(&self, request: &InferRequest) -> Result<InferOutput, InferError>;
}

/// The models this engine serves over the protocol, by name.
#[derive(Clone, Default)]
pub struct Repository {
    models: BTreeMap<String, Arc<dyn Model>>,
}

impl std::fmt::Debug for Repository {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Repository")
            .field("models", &self.models.keys().collect::<Vec<_>>())
            .finish()
    }
}

impl Repository {
    /// A repository of `models`; a later model of the same name replaces an earlier one.
    #[must_use]
    pub fn new(models: impl IntoIterator<Item = Arc<dyn Model>>) -> Self {
        Self {
            models: models
                .into_iter()
                .map(|m| (m.name().to_owned(), m))
                .collect(),
        }
    }

    /// The names, sorted.
    #[must_use]
    pub fn names(&self) -> Vec<&str> {
        self.models.keys().map(String::as_str).collect()
    }

    /// The model `name` at `version` (any version when `None` or empty).
    ///
    /// # Errors
    ///
    /// [`InferError::not_found`] for an unknown name or a version it does not have.
    pub fn get(&self, name: &str, version: Option<&str>) -> Result<&Arc<dyn Model>, InferError> {
        let model = self
            .models
            .get(name)
            .ok_or_else(|| InferError::not_found(format!("unknown model {name:?}")))?;
        match version {
            Some(v) if !v.is_empty() && v != model.version() => {
                Err(InferError::not_found(format!(
                    "model {name:?} has no version {v:?}; it serves {:?}",
                    model.version()
                )))
            }
            _ => Ok(model),
        }
    }

    /// Runs `request` on `name`: checks the inputs against the model's metadata, runs it, and
    /// keeps the outputs asked for.
    ///
    /// # Errors
    ///
    /// Unknown model or version, an input the model does not take or with the wrong type, an
    /// unknown output, or the model's own error.
    pub async fn infer(
        &self,
        name: &str,
        version: Option<&str>,
        request: &InferRequest,
    ) -> Result<InferOutput, InferError> {
        let model = self.get(name, version)?;
        let wanted = model.inputs();
        for input in &request.inputs {
            let meta = wanted
                .iter()
                .find(|m| m.name == input.name)
                .ok_or_else(|| {
                    InferError::bad(format!("model {name:?} has no input {:?}", input.name))
                })?;
            if meta.datatype != input.datatype {
                return Err(InferError::bad(format!(
                    "input {:?} must be {}, not {}",
                    input.name,
                    meta.datatype.name(),
                    input.datatype.name()
                )));
            }
        }
        let known = model.outputs();
        if let Some(unknown) = request
            .outputs
            .iter()
            .find(|o| !known.iter().any(|m| m.name == o.as_str()))
        {
            return Err(InferError::bad(format!(
                "model {name:?} has no output {unknown:?}"
            )));
        }
        let mut out = model.infer(request).await?;
        if !request.outputs.is_empty() {
            out.outputs.retain(|t| request.outputs.contains(&t.name));
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Echo;

    #[tonic::async_trait]
    impl Model for Echo {
        fn name(&self) -> &str {
            "echo"
        }
        fn version(&self) -> &str {
            "abc"
        }
        fn inputs(&self) -> Vec<TensorMeta> {
            vec![TensorMeta {
                name: "x",
                datatype: Datatype::Fp32,
                shape: vec![-1],
            }]
        }
        fn outputs(&self) -> Vec<TensorMeta> {
            vec![
                TensorMeta {
                    name: "y",
                    datatype: Datatype::Fp32,
                    shape: vec![-1],
                },
                TensorMeta {
                    name: "n",
                    datatype: Datatype::Int64,
                    shape: vec![1],
                },
            ]
        }
        async fn infer(&self, request: &InferRequest) -> Result<InferOutput, InferError> {
            let x = request.input("x")?;
            Ok(InferOutput {
                outputs: vec![
                    Tensor {
                        name: "y".into(),
                        ..x.clone()
                    },
                    Tensor {
                        name: "n".into(),
                        datatype: Datatype::Int64,
                        shape: vec![1],
                        data: Data::Int(vec![i128::try_from(x.data.len()).unwrap_or(0)]),
                    },
                ],
            })
        }
    }

    fn request(datatype: Datatype, outputs: &[&str]) -> InferRequest {
        let data = match datatype {
            Datatype::Fp32 => Data::Fp32(vec![1.0, 2.0]),
            _ => Data::Int(vec![1, 2]),
        };
        InferRequest {
            id: Some("42".into()),
            inputs: vec![Tensor::new("x".into(), datatype, vec![2], data).unwrap()],
            outputs: outputs.iter().map(|s| (*s).to_owned()).collect(),
            class: Class::Interactive,
        }
    }

    fn repo() -> Repository {
        Repository::new([Arc::new(Echo) as Arc<dyn Model>])
    }

    #[tokio::test]
    async fn requested_outputs_are_kept_and_all_by_default() {
        let all = repo()
            .infer("echo", None, &request(Datatype::Fp32, &[]))
            .await
            .unwrap();
        assert_eq!(all.outputs.len(), 2);
        let one = repo()
            .infer("echo", Some("abc"), &request(Datatype::Fp32, &["n"]))
            .await
            .unwrap();
        assert_eq!(one.outputs.len(), 1);
        assert_eq!(one.outputs[0].data, Data::Int(vec![2]));
    }

    #[tokio::test]
    async fn names_versions_inputs_and_outputs_are_checked() {
        let r = repo();
        let req = request(Datatype::Fp32, &[]);
        assert_eq!(
            r.infer("Echo", None, &req).await.unwrap_err().kind,
            ErrorKind::NotFound
        );
        assert_eq!(
            r.infer("echo", Some("zzz"), &req).await.unwrap_err().kind,
            ErrorKind::NotFound
        );
        let wrong_type = request(Datatype::Int32, &[]);
        let e = r.infer("echo", None, &wrong_type).await.unwrap_err();
        assert_eq!(e.kind, ErrorKind::BadRequest);
        assert!(e.message.contains("must be FP32"), "{}", e.message);
        let unknown = request(Datatype::Fp32, &["z"]);
        assert_eq!(
            r.infer("echo", None, &unknown).await.unwrap_err().kind,
            ErrorKind::BadRequest
        );
    }
}
