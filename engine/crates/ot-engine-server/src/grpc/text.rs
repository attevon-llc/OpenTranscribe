//! The `Text` service: contract v1's text RPCs over [`TextService`].
//!
//! Each RPC checks the request's `required_features` against the roles this process serves,
//! reads its admission class and fairness key, and maps the reply field for field. Errors keep
//! the engine-wide mapping (`status::to_status`); the two `Text`-only refusals carry their own
//! reasons: a role this process does not serve is `FAILED_PRECONDITION` / `UNKNOWN_FEATURE`
//! (the client sends the call to an engine that advertises it), a model it does not serve is
//! `FAILED_PRECONDITION` / `MODEL_NOT_SERVED`.

use std::sync::Arc;

use ot_engine_core::{EngineError, FairnessKey};
use ot_engine_proto::v1 as pb;
use ot_engine_text::{
    Admit, CodePointRange, NerOptions, Revised, TextError, TextService, TextSpan,
};
use tonic::{Code, Request, Response, Status};

use super::convert::class;
use super::status::{status_with_reason, to_status};
use crate::ingest::invalid;
use crate::state::Features;

/// The gRPC `Text` service.
pub struct TextGrpc {
    service: Arc<TextService>,
    features: Features,
}

/// The tonic server for `service`, with message sizes set from `server.max_message_bytes`.
#[must_use]
pub fn service(
    service: Arc<TextService>,
    max_message_bytes: usize,
) -> pb::text_server::TextServer<TextGrpc> {
    // The served roles' names are contract features (a test checks), so this cannot fail; an
    // empty set would refuse every request that lists a feature, the safe direction.
    let features = Features::new(service.features()).unwrap_or_default();
    pb::text_server::TextServer::new(TextGrpc { service, features })
        .max_decoding_message_size(max_message_bytes)
        .max_encoding_message_size(max_message_bytes)
}

/// The status of a failed `Text` call.
#[must_use]
pub fn text_status(e: &TextError, service: &TextService) -> Status {
    match e {
        TextError::Engine(e) => to_status(e, &service.readiness_state()),
        TextError::RoleNotServed(_) => status_with_reason(
            Code::FailedPrecondition,
            &e.to_string(),
            pb::ErrorReason::UnknownFeature,
            None,
        ),
        TextError::ModelNotServed { .. } => status_with_reason(
            Code::FailedPrecondition,
            &e.to_string(),
            pb::ErrorReason::ModelNotServed,
            None,
        ),
    }
}

fn admit(priority: pb::Priority, fairness_key: &[u8]) -> Result<Admit, EngineError> {
    let class = class(priority)?;
    let key = FairnessKey::from_wire(fairness_key)
        .ok_or_else(|| invalid("fairness_key must be empty or 16 bytes"))?;
    Ok(Admit { class, key })
}

fn spans(items: Vec<Vec<TextSpan>>) -> Vec<pb::TextSpans> {
    items
        .into_iter()
        .map(|s| pb::TextSpans {
            spans: s
                .into_iter()
                .map(|t| pb::TextSpan {
                    start: t.start,
                    end: t.end,
                    entity: t.entity,
                    score: t.score,
                    recognizer: t.recognizer,
                })
                .collect(),
        })
        .collect()
}

fn sentences(items: Vec<Vec<CodePointRange>>) -> Vec<pb::TextSentences> {
    items
        .into_iter()
        .map(|s| pb::TextSentences {
            sentences: s
                .into_iter()
                .map(|r| pb::CodePointRange {
                    start: r.start,
                    end: r.end,
                })
                .collect(),
        })
        .collect()
}

impl TextGrpc {
    fn fail(&self, e: impl Into<TextError>) -> Status {
        text_status(&e.into(), &self.service)
    }

    fn admit(
        &self,
        required: &[String],
        priority: pb::Priority,
        key: &[u8],
    ) -> Result<Admit, Status> {
        self.features.require(required)?;
        admit(priority, key).map_err(|e| self.fail(e))
    }
}

#[tonic::async_trait]
impl pb::text_server::Text for TextGrpc {
    async fn classify(
        &self,
        request: Request<pb::ClassifyRequest>,
    ) -> Result<Response<pb::ClassifyReply>, Status> {
        let r = request.into_inner();
        let a = self.admit(&r.required_features, r.priority(), &r.fairness_key)?;
        let Revised { revision, items } = self
            .service
            .classify(a, &r.model_id, r.texts)
            .await
            .map_err(|e| self.fail(e))?;
        Ok(Response::new(pb::ClassifyReply {
            model_revision: revision,
            items: items
                .into_iter()
                .map(|s| pb::LabelScores {
                    scores: s.into_iter().collect(),
                })
                .collect(),
        }))
    }

    async fn rerank(
        &self,
        request: Request<pb::RerankRequest>,
    ) -> Result<Response<pb::RerankReply>, Status> {
        let r = request.into_inner();
        let a = self.admit(&r.required_features, r.priority(), &r.fairness_key)?;
        let Revised { revision, items } = self
            .service
            .rerank(a, &r.model_id, r.query, r.passages)
            .await
            .map_err(|e| self.fail(e))?;
        Ok(Response::new(pb::RerankReply {
            model_revision: revision,
            logits: items,
        }))
    }

    async fn embed_text(
        &self,
        request: Request<pb::EmbedTextRequest>,
    ) -> Result<Response<pb::EmbedTextReply>, Status> {
        let r = request.into_inner();
        let a = self.admit(&r.required_features, r.priority(), &r.fairness_key)?;
        let Revised { revision, items } = self
            .service
            .embed(a, &r.model_id, r.texts)
            .await
            .map_err(|e| self.fail(e))?;
        Ok(Response::new(pb::EmbedTextReply {
            model_revision: revision,
            vectors: items
                .vectors
                .into_iter()
                .map(|values| pb::TextVector { values })
                .collect(),
            prompt_tokens: items.prompt_tokens,
        }))
    }

    async fn ner(
        &self,
        request: Request<pb::NerRequest>,
    ) -> Result<Response<pb::NerReply>, Status> {
        let r = request.into_inner();
        let a = self.admit(&r.required_features, r.priority(), &r.fairness_key)?;
        let options = NerOptions {
            labels: r.labels,
            threshold: r.threshold,
            flat_ner: r.flat_ner,
            multi_label: r.multi_label,
        };
        let Revised { revision, items } = self
            .service
            .ner(a, &r.model_id, r.texts, options)
            .await
            .map_err(|e| self.fail(e))?;
        Ok(Response::new(pb::NerReply {
            model_revision: revision,
            items: spans(items),
        }))
    }

    async fn detect_pii(
        &self,
        request: Request<pb::PiiRequest>,
    ) -> Result<Response<pb::PiiReply>, Status> {
        let r = request.into_inner();
        let a = self.admit(&r.required_features, r.priority(), &r.fairness_key)?;
        let ner = r.use_ner.then_some(r.ner_model_id.as_str());
        let Revised { revision, items } = self
            .service
            .detect_pii(a, r.texts, r.language, ner)
            .await
            .map_err(|e| self.fail(e))?;
        Ok(Response::new(pb::PiiReply {
            pii_revision: revision,
            items: spans(items),
        }))
    }

    async fn sentences(
        &self,
        request: Request<pb::SentencesRequest>,
    ) -> Result<Response<pb::SentencesReply>, Status> {
        let r = request.into_inner();
        let a = self.admit(&r.required_features, r.priority(), &r.fairness_key)?;
        let Revised { revision, items } = self
            .service
            .sentences(a, r.texts, r.language)
            .await
            .map_err(|e| self.fail(e))?;
        Ok(Response::new(pb::SentencesReply {
            splitter_revision: revision,
            items: sentences(items),
        }))
    }
}
