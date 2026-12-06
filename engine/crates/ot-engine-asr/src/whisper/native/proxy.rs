//! The runner thread's executor: the model runner's [`Continuous`] loop (class priority,
//! fairness, continuous refill) stays exactly as it is, and each `admit` and `step` is one call
//! to the device thread that owns the lanes (`resident`).
//!
//! Under the card's registry ([`Residence::Registry`]) the proxy makes the model resident before
//! it admits a batch (`acquire_waiting`, which loads it or waits for room until
//! `admission.load_wait_s`), holds the model handle while anything is in flight, and drops it when
//! the lanes run dry, so the registry may evict the model once nothing is queued either.

use std::sync::Arc;

use ot_engine_gpu::batcher::Batch;
use ot_engine_gpu::runner::Continuous;
use ot_engine_gpu::{ModelHandle, ModelId, ModelRegistry, RegistryError};

use super::exec::{Kind, Work, reject};
use super::loader::LoadedWhisper;
use super::resident::{ADMIT_TIMEOUT, DeviceLink, LOAD_POLL, LinkError, Reply, STEP_TIMEOUT};
use crate::error::AsrError;

/// Who decides when the model is on the card.
#[derive(Debug)]
pub(crate) enum Residence {
    /// The card's registry.
    Registry {
        registry: ModelRegistry,
        id: ModelId,
    },
    /// Loaded once at start, until shutdown: the host lane, or no card.
    Fixed,
}

/// The runner's view of the model on the device thread.
#[derive(Debug)]
pub(crate) struct Proxy {
    residence: Residence,
    link: Arc<DeviceLink>,
    /// Held while anything is in flight (registry only).
    handle: Option<ModelHandle>,
    /// The last answer's room.
    room: u32,
    /// Set when the device thread stopped answering; every later batch fails at once.
    broken: Option<String>,
}

impl Proxy {
    /// A proxy over the device thread; `room` is the room of a model already loaded.
    pub(crate) fn new(residence: Residence, link: Arc<DeviceLink>, room: u32) -> Self {
        Self {
            residence,
            link,
            handle: None,
            room,
            broken: None,
        }
    }

    /// Whether the registry may have the model off the card: no handle is held.
    fn absent(&self) -> bool {
        matches!(self.residence, Residence::Registry { .. }) && self.handle.is_none()
    }

    /// Makes the model resident for `batch`, waiting since its oldest item was queued.
    fn ensure_resident(&mut self, batch: &Batch<Work, Kind>) -> Result<(), RegistryError> {
        let Residence::Registry { registry, id } = &self.residence else {
            return Ok(());
        };
        if self.handle.is_some() {
            return Ok(());
        }
        let waited = batch
            .items
            .iter()
            .map(|i| i.queued)
            .max()
            .unwrap_or_default();
        let now = registry.now();
        let since = now.checked_sub(waited).unwrap_or(now);
        let handle = registry.acquire_waiting(id, since, LOAD_POLL)?;
        if let Some(loaded) = handle.model().as_any().downcast_ref::<LoadedWhisper>() {
            self.room = loaded.room;
        }
        self.handle = Some(handle);
        Ok(())
    }

    fn answer(&mut self, answer: Result<Reply, LinkError>) -> bool {
        match answer {
            Ok(reply) => {
                self.room = reply.room;
                reply.busy
            }
            Err(e) => {
                self.broken = Some(e.to_string());
                false
            }
        }
    }
}

impl Continuous<Work, Kind> for Proxy {
    fn room(&self) -> u32 {
        if self.broken.is_some() {
            // A broken device takes everything queued, so each item fails at once.
            u32::MAX
        } else if self.absent() {
            // One window brings the model in; the lane's real room is known once it is built
            // (a refused lease halves the groups), and the runner asks again at once.
            1
        } else {
            self.room
        }
    }

    fn admit(&mut self, batch: Batch<Work, Kind>) {
        if let Some(reason) = &self.broken {
            reject(batch, &|| AsrError::Backend(reason.clone()));
            return;
        }
        if let Err(e) = self.ensure_resident(&batch) {
            reject(batch, &|| AsrError::from(e.clone()));
            return;
        }
        let answer = self.link.admit(batch, ADMIT_TIMEOUT);
        if !self.answer(answer) {
            self.handle = None;
        }
    }

    fn step(&mut self) -> bool {
        if self.broken.is_some() || self.absent() {
            return false;
        }
        let answer = self.link.step(STEP_TIMEOUT);
        let busy = self.answer(answer);
        if !busy {
            // The lanes ran dry: the work count falls and the model may be evicted.
            self.handle = None;
        }
        busy
    }
}
