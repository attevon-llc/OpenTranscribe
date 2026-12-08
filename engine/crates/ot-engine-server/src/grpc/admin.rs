//! The `Admin` service: contract version, features, identity and free capacity.

use std::collections::HashMap;
use std::sync::Arc;

use ot_engine_core::Class;
use ot_engine_live::protocol::LiveEngineKind;
use ot_engine_proto::v1 as pb;
use tonic::{Request, Response, Status};

use crate::state::Shared;

/// The `Admin` service.
#[derive(Clone)]
pub struct AdminService {
    shared: Arc<Shared>,
}

impl AdminService {
    /// The service over the shared state.
    #[must_use]
    pub const fn new(shared: Arc<Shared>) -> Self {
        Self { shared }
    }
}

#[tonic::async_trait]
impl pb::admin_service_server::AdminService for AdminService {
    async fn capacity(
        &self,
        _request: Request<pb::CapacityRequest>,
    ) -> Result<Response<pb::CapacityResponse>, Status> {
        let s = &self.shared;
        let (major, minor) = ot_engine_proto::CONTRACT_VERSION;
        let queue_depth: HashMap<String, u32> = [Class::Interactive, Class::Bulk, Class::Backfill]
            .into_iter()
            .map(|c| {
                let depth = s.jobs.as_ref().map_or(0, |j| j.queue_depth(c));
                (
                    c.as_str().to_owned(),
                    u32::try_from(depth).unwrap_or(u32::MAX),
                )
            })
            .collect();
        let live_slots_free_by_kind: HashMap<String, u32> = s
            .live_slots
            .as_ref()
            .map(|t| {
                LiveEngineKind::ALL
                    .into_iter()
                    .map(|k| (k.as_str().to_owned(), t.free(k)))
                    .collect()
            })
            .unwrap_or_default();
        Ok(Response::new(pb::CapacityResponse {
            contract_version: Some(pb::ContractVersion { major, minor }),
            features: s.features.names(),
            engine_id: s.info.engine_id.clone(),
            engine_version: s.info.engine_version.to_owned(),
            // Filled by the GPU host layer (L1-G2a) once it reports the card.
            gpu: None,
            config_sha256: s.info.config_sha256.clone(),
            free_audio_seconds: s.admission.snapshot().free_audio_s,
            queue_depth,
            loaded_models: s.loaded_models.clone(),
            live_slots_free: s.live_slots.as_ref().map_or(0, |t| t.free_total()),
            live_slots_free_by_kind,
        }))
    }
}
