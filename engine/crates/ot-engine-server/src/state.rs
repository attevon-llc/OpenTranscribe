//! State shared by the gRPC services and the HTTP routes.

use std::collections::BTreeSet;
use std::sync::{Arc, PoisonError};

use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::registry::JobRegistry;
use ot_engine_core::{Admission, Readiness};
use ot_engine_proto::v1 as pb;
use tonic::{Code, Status};

use crate::grpc::status::status_with_reason;
use crate::registry_record::GpuCard;

/// The job registry the `Jobs` service serves.
pub(crate) type Jobs = JobRegistry<pb::SubmitRequest, pb::JobResult>;

/// A feature name a component asked to advertise that contract v1 does not define.
#[derive(Debug, thiserror::Error)]
#[error("feature {0:?} is not defined by contract v1 (ot_engine_proto::FEATURES)")]
pub struct UnknownFeature(pub String);

/// The features this engine serves (versioning rule 2 of `engine.proto`).
#[derive(Clone, Default)]
pub struct Features(BTreeSet<&'static str>, Option<LiveFeatures>);

impl std::fmt::Debug for Features {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_tuple("Features").field(&self.all()).finish()
    }
}

/// The live features, asked at every read: they change when a streaming set is installed while
/// the engine runs.
pub(crate) type LiveFeatures = Arc<dyn Fn() -> Vec<&'static str> + Send + Sync>;

impl Features {
    /// A feature set; every name must be one contract v1 defines.
    ///
    /// # Errors
    ///
    /// [`UnknownFeature`] for a name outside `ot_engine_proto::FEATURES`.
    pub(crate) fn new(
        names: impl IntoIterator<Item = &'static str>,
    ) -> Result<Self, UnknownFeature> {
        let mut set = BTreeSet::new();
        for name in names {
            if !ot_engine_proto::FEATURES.contains(&name) {
                return Err(UnknownFeature(name.to_owned()));
            }
            set.insert(name);
        }
        Ok(Self(set, None))
    }

    /// These features and the live ones `live` gives at each read.
    #[must_use]
    pub(crate) fn with_live(self, live: LiveFeatures) -> Self {
        Self(self.0, Some(live))
    }

    /// Every served name: the fixed ones and the live ones now.
    fn all(&self) -> BTreeSet<&'static str> {
        let mut all = self.0.clone();
        if let Some(live) = &self.1 {
            all.extend(
                live()
                    .into_iter()
                    .filter(|f| ot_engine_proto::FEATURES.contains(f)),
            );
        }
        all
    }

    /// The names, sorted.
    #[must_use]
    pub(crate) fn names(&self) -> Vec<String> {
        self.all().iter().map(|s| (*s).to_owned()).collect()
    }

    /// Refuses a request that needs a feature this engine does not serve.
    ///
    /// # Errors
    ///
    /// `FAILED_PRECONDITION` with reason `UNKNOWN_FEATURE`, naming the missing features.
    pub(crate) fn require(&self, required: &[String]) -> Result<(), Status> {
        let missing: Vec<&str> = required
            .iter()
            .map(String::as_str)
            .filter(|f| !self.all().contains(f))
            .collect();
        if missing.is_empty() {
            return Ok(());
        }
        Err(status_with_reason(
            Code::FailedPrecondition,
            &format!("this engine does not serve: {}", missing.join(", ")),
            pb::ErrorReason::UnknownFeature,
            None,
        ))
    }
}

/// The card's latest NVML sample, written by the sampler's sink and read into the registry record.
/// One engine process runs on one card, so there is one cell; it stays empty on a CPU engine.
#[derive(Debug, Default)]
pub(crate) struct GpuCardCell(std::sync::Mutex<Option<GpuCard>>);

impl GpuCardCell {
    /// Replaces the card's latest sample.
    pub(crate) fn set(&self, card: GpuCard) {
        *self.0.lock().unwrap_or_else(PoisonError::into_inner) = Some(card);
    }

    /// Forgets the card: the sampler is not producing samples.
    pub(crate) fn clear(&self) {
        *self.0.lock().unwrap_or_else(PoisonError::into_inner) = None;
    }

    /// The latest sample, `None` before the first one and on a CPU engine.
    pub(crate) fn get(&self) -> Option<GpuCard> {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }
}

/// This process's card.
pub(crate) static GPU_CARD: GpuCardCell = GpuCardCell(std::sync::Mutex::new(None));

/// Identity reported by `/healthz` and `AdminService.Capacity`.
#[derive(Debug, Clone)]
pub struct EngineInfo {
    /// Stable id of this process (a UUID chosen at start).
    pub engine_id: String,
    /// The binary's version.
    pub engine_version: &'static str,
    /// The resolved GPU profile.
    pub profile: String,
    /// sha256 of the effective configuration.
    pub config_sha256: String,
}

impl Shared {
    /// The models loaded and ready: those the registrations loaded at start, and those an install
    /// from the admin surface registered since (`models::install::Installer::activated`), less
    /// those whose set was removed since (`Installer::withdrawn`).
    #[must_use]
    pub(crate) fn loaded_models(&self) -> Vec<String> {
        let mut models = self.loaded_models.clone();
        if let Some(installer) = &self.installer {
            for model in installer.activated() {
                if !models.contains(&model) {
                    models.push(model);
                }
            }
            let withdrawn = installer.withdrawn();
            models.retain(|m| !withdrawn.contains(m));
        }
        models
    }
}

/// Everything a request handler reads.
pub struct Shared {
    /// Readiness.
    pub readiness: Readiness,
    /// Metrics.
    pub metrics: Arc<EngineMetrics>,
    /// Admission (for `free_audio_seconds`).
    pub admission: Admission,
    /// The job registry, when a job pipeline is registered.
    pub jobs: Option<Jobs>,
    /// Served features.
    pub features: Features,
    /// Identity.
    pub info: EngineInfo,
    /// `server.result_chunk_bytes`.
    pub result_chunk_bytes: usize,
    /// Models loaded and ready (filled by the lanes that load models).
    pub loaded_models: Vec<String>,
    /// Extra `/healthz` fields from the registrations.
    pub health: serde_json::Map<String, serde_json::Value>,
    /// Why a registration left the engine not ready, if one did.
    pub not_ready: Option<String>,
    /// The models served over the Open Inference Protocol v2.
    pub oip: crate::oip::Repository,
    /// Each configured role's health.
    pub roles: crate::role_health::RoleHealth,
    /// The catalog profile floor and what it offers.
    pub catalog: crate::catalog::CatalogPolicy,
    /// The installs of model sets started from the API, over the models root.
    pub installer: Option<Arc<crate::models::install::Installer>>,
    /// The live sequence slots, when live sessions are configured.
    pub live_slots:
        Option<ot_engine_live::slots::SlotTable<ot_engine_live::protocol::LiveEngineKind>>,
}

impl std::fmt::Debug for Shared {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Shared")
            .field("result_chunk_bytes", &self.result_chunk_bytes)
            .field("loaded_models", &self.loaded_models)
            .field("not_ready", &self.not_ready)
            .finish_non_exhaustive()
    }
}

#[cfg(test)]
mod live_feature_tests {
    use std::sync::Arc;
    use std::sync::atomic::{AtomicBool, Ordering};

    use super::Features;

    /// The live features are asked at every read: a streaming set installed while the engine runs
    /// is advertised (and required) at once, with no restart.
    #[test]
    fn live_features_are_read_at_every_ask() {
        let installed = Arc::new(AtomicBool::new(false));
        let seen = Arc::clone(&installed);
        let features = Features::new(["admin.capacity"])
            .unwrap()
            .with_live(Arc::new(move || {
                if seen.load(Ordering::SeqCst) {
                    vec![
                        "live.nvidia_streaming",
                        "live.nvidia_streaming.multilingual",
                    ]
                } else {
                    Vec::new()
                }
            }));
        assert_eq!(features.names(), ["admin.capacity"]);
        assert!(
            features
                .require(&["live.nvidia_streaming".to_owned()])
                .is_err()
        );
        installed.store(true, Ordering::SeqCst);
        assert_eq!(
            features.names(),
            [
                "admin.capacity",
                "live.nvidia_streaming",
                "live.nvidia_streaming.multilingual"
            ]
        );
        assert!(
            features
                .require(&["live.nvidia_streaming".to_owned()])
                .is_ok()
        );
    }
}
