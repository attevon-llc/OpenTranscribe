//! Native Whisper as a model of the card's registry (plan
//! `v080_whisper_loader_and_batch_invariance` section 6.2): the registry decides when the model
//! is on the card, and the device thread builds and drops it when told.
//!
//! The registry's lease is the whole resident footprint (weights, both lanes, a log-mel batch;
//! section 6.4), so making room for Whisper evicts other models for all of it; the lanes are
//! sub-leased inside it on the device thread, and the workspace per unit is 0. Where the slot's
//! lane does not fit beside what cannot be evicted, the lease is the largest decode lane that
//! does, down to one group ([`ModelLoader::fit`]), and the device thread builds exactly that lane.

use std::any::Any;
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

use ot_engine_gpu::{Fit, Lease, LoadError, LoadedModel, ModelLoader};

use super::device::LaneSizing;
use super::resident::{DeviceLink, LOAD_TIMEOUT, UNLOAD_TIMEOUT};

/// The registry's adapter over the device thread.
#[derive(Debug)]
pub(crate) struct WhisperLoader {
    link: Arc<DeviceLink>,
    sizing: LaneSizing,
    generation: AtomicU64,
}

impl WhisperLoader {
    /// An adapter leasing the model's resident bytes as `sizing` fits them.
    pub(crate) fn new(link: Arc<DeviceLink>, sizing: LaneSizing) -> Self {
        Self {
            link,
            sizing,
            generation: AtomicU64::new(0),
        }
    }
}

/// The registry's token for one residency: its generation (1 for the first load) and the decode
/// lane's room as built.
#[derive(Debug)]
pub(crate) struct LoadedWhisper {
    pub(crate) generation: u64,
    pub(crate) room: u32,
}

impl LoadedModel for LoadedWhisper {
    fn as_any(&self) -> &dyn Any {
        self
    }
}

impl ModelLoader for WhisperLoader {
    /// Everything that stays resident at the slot's lane, not only the weights.
    fn weights_bytes(&self) -> u64 {
        self.sizing.largest
    }

    /// Everything that stays resident at a lane of one group.
    fn min_weights_bytes(&self) -> u64 {
        self.sizing.smallest
    }

    /// The most decode groups whose resident model fits in `room`.
    fn fit(&self, room: u64) -> Option<Fit> {
        match self.sizing.fit(room) {
            Ok(fit) => fit.map(|(shape, bytes)| Fit {
                bytes,
                batch: u32::try_from(shape.groups).ok(),
            }),
            Err(e) => {
                tracing::error!(error = %e, "the Whisper lane could not be sized; the model is not loaded");
                None
            }
        }
    }

    /// The lanes are sub-leased inside the resident lease; a unit needs nothing more.
    fn workspace_bytes(&self, _class: u32) -> u64 {
        0
    }

    fn load(&self, weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError> {
        let room = self.link.load(Some(weights.bytes()), LOAD_TIMEOUT)?;
        let generation = self.generation.fetch_add(1, Ordering::Relaxed) + 1;
        tracing::info!(generation, room, "the native Whisper model is resident");
        Ok(Arc::new(LoadedWhisper { generation, room }))
    }

    /// Runs with the registry's lock held: bounded by `UNLOAD_TIMEOUT`, and a timeout has
    /// already tripped the fault latch through the link.
    fn unload(&self, model: Arc<dyn LoadedModel>) {
        let generation = model
            .as_any()
            .downcast_ref::<LoadedWhisper>()
            .map(|m| m.generation);
        match self.link.unload(UNLOAD_TIMEOUT) {
            Ok(()) => tracing::info!(?generation, "the native Whisper model is unloaded"),
            Err(e) => tracing::error!(
                ?generation,
                error = %e,
                "the native Whisper model did not unload; its device memory may still be held"
            ),
        }
    }
}
