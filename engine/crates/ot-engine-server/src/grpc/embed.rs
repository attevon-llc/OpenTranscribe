//! The `Embed` service: speaker embeddings for windows of one recording, in request order.
//!
//! Replaces the v0.7.0 sidecar's `/embed_window` with a batched call. Each item's windows are cut by the
//! configured window rule, embedded on the shared model runner, and pooled; the reply carries
//! the vector, a quality figure and why an item has no vector. The math mode and the window rule
//! are the engine's configuration, reported in the reply's provenance: they are fixed when the
//! model loads, so a per-request override would need a second weight copy.

use std::sync::Arc;

use ot_engine_core::{EngineError, FairnessKey};
use ot_engine_diar::{EmbedDone, EmbedItemSpec, Skip};
use ot_engine_proto::v1 as pb;
use tonic::{Request, Response, Status};

use super::convert::{class, wire_gender};
use super::status::to_status;
use crate::diar::{EmbedAudio, EmbedIn, Embedder};
use crate::ingest::{f32le_samples, invalid};
use crate::speakers::cluster::ClusterService;
use crate::state::Features;

/// The features an `Embed` request may require.
const SERVED: [&str; 2] = ["embed.windows", "embed.quality"];

/// The service over an [`Embedder`].
pub(crate) struct EmbedService {
    embedder: Arc<Embedder>,
    features: Features,
    cluster: ClusterService,
}

impl std::fmt::Debug for EmbedService {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EmbedService").finish_non_exhaustive()
    }
}

/// The tonic server for `embedder`, with message sizes set from `server.max_message_bytes`.
#[must_use]
pub(crate) fn service(
    embedder: Arc<Embedder>,
    max_message_bytes: usize,
) -> pb::embed_service_server::EmbedServiceServer<EmbedService> {
    // `SERVED` names are in the contract, so this cannot fail; an empty set would refuse every
    // request that lists a feature, which is the safe direction.
    let served = SERVED
        .into_iter()
        .chain(embedder.serves_gender().then_some("embed.gender"));
    let features = Features::new(served).unwrap_or_default();
    pb::embed_service_server::EmbedServiceServer::new(EmbedService {
        embedder,
        features,
        cluster: ClusterService::default(),
    })
    .max_decoding_message_size(max_message_bytes)
    .max_encoding_message_size(max_message_bytes)
}

fn skip_reason(s: Skip) -> pb::SkipReason {
    match s {
        Skip::NoWindows => pb::SkipReason::NoWindows,
        Skip::TooShort => pb::SkipReason::TooShort,
        Skip::OutOfRange => pb::SkipReason::OutOfRange,
    }
}

fn reply(done: EmbedDone, provenance: pb::Provenance) -> pb::EmbedResponse {
    let vectors = done
        .results
        .into_iter()
        .map(|r| match r.outcome {
            Ok(p) => pb::EmbedVector {
                item_id: r.id,
                vector: p.vector.to_vec(),
                quality: p.quality,
                windows_used: p.windows_used,
                skipped: pb::SkipReason::Unspecified.into(),
                gender: r.gender.as_ref().map(wire_gender),
            },
            Err(skip) => pb::EmbedVector {
                item_id: r.id,
                vector: Vec::new(),
                quality: None,
                windows_used: 0,
                skipped: skip_reason(skip).into(),
                gender: r.gender.as_ref().map(wire_gender),
            },
        })
        .collect();
    pb::EmbedResponse {
        vectors,
        provenance: Some(provenance),
    }
}

impl EmbedService {
    fn status(&self, e: &EngineError) -> Status {
        to_status(e, &self.embedder.state())
    }

    fn build(&self, req: pb::EmbedRequest) -> Result<(EmbedIn, f64), EngineError> {
        let windows: usize = req.items.iter().map(|i| i.windows.len()).sum();
        if windows > self.embedder.max_windows_per_request() {
            return Err(invalid(&format!(
                "the request names {windows} windows; the limit is {}",
                self.embedder.max_windows_per_request()
            )));
        }
        let audio = match req.input {
            Some(pb::embed_request::Input::Source(source)) => EmbedAudio::Source {
                source,
                audio_stream_index: req.audio_stream_index,
            },
            Some(pb::embed_request::Input::SamplesF32le(bytes)) => {
                EmbedAudio::Samples(Arc::new(f32le_samples(&bytes)?))
            }
            None => return Err(invalid("the request has no audio")),
        };
        let mut covered = 0.0_f64;
        let items = req
            .items
            .into_iter()
            .map(|item| {
                let windows: Vec<(f64, f64)> =
                    item.windows.iter().map(|w| (w.start_s, w.end_s)).collect();
                covered += windows
                    .iter()
                    .map(|(s, e)| (e - s).max(0.0))
                    .filter(|d| d.is_finite())
                    .sum::<f64>();
                EmbedItemSpec {
                    id: item.item_id,
                    windows,
                }
            })
            .collect();
        Ok((
            EmbedIn {
                audio,
                items,
                request_gender: req.request_gender,
            },
            covered,
        ))
    }
}

#[tonic::async_trait]
impl pb::embed_service_server::EmbedService for EmbedService {
    async fn embed(
        &self,
        request: Request<pb::EmbedRequest>,
    ) -> Result<Response<pb::EmbedResponse>, Status> {
        let req = request.into_inner();
        self.features.require(&req.required_features)?;
        let class = class(req.priority()).map_err(|e| self.status(&e))?;
        let fairness = FairnessKey::from_wire(&req.fairness_key)
            .ok_or_else(|| self.status(&invalid("fairness_key must be empty or 16 bytes")))?;
        let (input, covered) = self.build(req).map_err(|e| self.status(&e))?;
        let done = self
            .embedder
            .run(class, fairness, input, covered)
            .await
            .map_err(|e| self.status(&e))?;
        Ok(Response::new(reply(done, self.embedder.provenance())))
    }

    async fn cluster(
        &self,
        request: Request<tonic::Streaming<pb::ClusterRequest>>,
    ) -> Result<Response<pb::ClusterResponse>, Status> {
        let reply = self.cluster.run(&mut request.into_inner()).await?;
        Ok(Response::new(reply))
    }
}
