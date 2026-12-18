//! An alignment model as a model of the card's registry (ALIGN-VRAM): leased, loaded, evicted and
//! reported like every other model on the card, so the room check, the out-of-memory retry, the
//! per-role health and the eviction for another model count it.
//!
//! The lease is the model's own device bytes, known from the set's JSON files before it loads
//! ([`ot_engine_align::device_bytes`]: the FP16 weights and the scratch of the longest clip); a
//! unit needs no workspace beyond it. The model is lazy: it loads on the first alignment that
//! needs it and, once idle past `registry.min_residency_s`, is given back when another model needs
//! the room.

use std::any::Any;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_align::{AlignDevice, AlignProvenance, Aligner, device_bytes, load_aligner};
use ot_engine_core::{Class, EngineError};
use ot_engine_gpu::{
    Lease, LoadError, LoadedModel, ModelHandle, ModelId, ModelLoader, ModelRegistry, ModelSpec,
    Residency,
};

/// How often a request waiting for room asks the registry again (the text encoders' and
/// Whisper's figure).
const LOAD_POLL: Duration = Duration::from_millis(250);

/// One language's set, as the registry loads it.
#[derive(Debug, Clone)]
pub(crate) struct AlignModel {
    /// The set's directory.
    pub dir: PathBuf,
    /// Where its weights came from.
    pub provenance: AlignProvenance,
    /// Where it runs: the card the registry places models on (the host reference in tests).
    pub device: AlignDevice,
    /// Longest chunk one pass sees, seconds.
    pub max_chunk_s: f64,
}

/// A loaded aligner, as the registry holds it.
struct LoadedAligner(Aligner);

impl LoadedModel for LoadedAligner {
    fn as_any(&self) -> &dyn Any {
        self
    }
}

/// The registry's adapter of one set.
struct AlignLoader {
    model: AlignModel,
    bytes: u64,
}

impl ModelLoader for AlignLoader {
    fn weights_bytes(&self) -> u64 {
        self.bytes
    }

    /// The scratch is allocated with the weights and counted in their lease.
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }

    fn load(&self, _weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        let m = &self.model;
        let aligner =
            load_aligner(&m.dir, &m.provenance, m.device, m.max_chunk_s).map_err(|e| {
                if e.is_out_of_memory() {
                    LoadError::OutOfMemory
                } else {
                    LoadError::Failed(e.to_string())
                }
            })?;
        Ok(Arc::new(LoadedAligner(aligner)))
    }

    fn unload(&self, model: Arc<dyn LoadedModel>) {
        drop(model);
    }
}

/// Registers `model` with `registry` as `id` (lazy; nothing loads here).
///
/// # Errors
///
/// The set's files do not describe a wav2vec2 model, or `id` is registered twice.
pub(crate) fn register(
    registry: &ModelRegistry,
    id: &str,
    model: AlignModel,
) -> Result<ModelId, String> {
    let bytes = device_bytes(&model.dir, &model.provenance).map_err(|e| e.to_string())?;
    let id = ModelId::new(id);
    // The alignment pass follows recognition in a job and answers an edit in the editor: the
    // interactive class, so it is evicted after the backfill and bulk models, as Whisper is.
    registry
        .register_as(
            ModelSpec {
                id: id.clone(),
                residency: Residency::Lazy,
                loader: Arc::new(AlignLoader { model, bytes }),
            },
            Class::Interactive,
        )
        .map_err(|e| e.to_string())?;
    tracing::info!(model = %id, device_bytes = bytes, "alignment model registered (loads on first use)");
    Ok(id)
}

/// The room check before any work: `FAILED_PRECONDITION` (`exceeds_vram_budget`, not retryable)
/// when the model can never be held under this budget, as for every other model of the card.
///
/// # Errors
///
/// That refusal.
pub(crate) fn admit(registry: &ModelRegistry, id: &ModelId) -> Result<(), EngineError> {
    Ok(registry.admit(id)?)
}

/// The model, loaded now if it is not on the card (waiting for room up to
/// `admission.load_wait_s`). Blocking: call it on the blocking pool.
///
/// # Errors
///
/// `RESOURCE_EXHAUSTED` when room cannot be made in time, `UNAVAILABLE` when the load fails.
pub(crate) fn acquire(registry: &ModelRegistry, id: &ModelId) -> Result<ModelHandle, EngineError> {
    Ok(registry.acquire_waiting(id, registry.now(), LOAD_POLL)?)
}

/// The aligner a handle holds.
///
/// # Errors
///
/// `INTERNAL` when the registry holds another model under this id.
pub(crate) fn aligner(handle: &ModelHandle) -> Result<&Aligner, EngineError> {
    handle
        .model()
        .as_any()
        .downcast_ref::<LoadedAligner>()
        .map(|l| &l.0)
        .ok_or_else(|| {
            EngineError::Internal(format!("model {} is not an alignment model", handle.id()))
        })
}
