//! The runner thread's executor: the model runner's [`Continuous`] loop (class priority,
//! fairness, continuous refill) stays exactly as it is, and each `admit` and `step` is one call
//! to the device thread that owns the lanes ([`super::resident`]).

use std::sync::Arc;

use ot_engine_gpu::batcher::Batch;
use ot_engine_gpu::runner::Continuous;

use super::exec::{Kind, Work, reject};
use super::resident::{ADMIT_TIMEOUT, DeviceLink, LinkError, Reply, STEP_TIMEOUT};
use crate::error::AsrError;

/// The runner's view of the model on the device thread.
#[derive(Debug)]
pub(crate) struct Proxy {
    link: Arc<DeviceLink>,
    /// The last answer's room.
    room: u32,
    /// Set when the device thread stopped answering; every later batch fails at once.
    broken: Option<String>,
}

impl Proxy {
    /// A proxy over a model loaded once, at start, until shutdown; `room` is the room the load
    /// reported.
    pub(crate) fn fixed(link: Arc<DeviceLink>, room: u32) -> Self {
        Self {
            link,
            room,
            broken: None,
        }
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
        // A broken device takes everything queued, so each item fails at once.
        if self.broken.is_some() {
            u32::MAX
        } else {
            self.room
        }
    }

    fn admit(&mut self, batch: Batch<Work, Kind>) {
        if let Some(reason) = &self.broken {
            reject(batch, &|| AsrError::Backend(reason.clone()));
            return;
        }
        let answer = self.link.admit(batch, ADMIT_TIMEOUT);
        self.answer(answer);
    }

    fn step(&mut self) -> bool {
        if self.broken.is_some() {
            return false;
        }
        let answer = self.link.step(STEP_TIMEOUT);
        self.answer(answer)
    }
}
