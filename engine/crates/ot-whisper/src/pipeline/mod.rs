//! The standalone window pipeline (`Transcriber`): windows from any number of
//! jobs enter a bounded source, are admitted into the lane in preferred batch sizes in the order
//! the source supplies, and come back in window order per job.
//!
//! The shape follows scriptrs' scheduler (`src/scheduler.rs` at `fdc42fd`: requests split into
//! windows, results put back by index, `max_requests` backpressure) and Triton's dynamic batcher
//! (`triton-inference-server/server/docs/user_guide/batcher.md`: `preferred_batch_size` equal to the captured graph sizes,
//! `preserve_ordering`). It runs on the caller's
//! thread, one per model (the engine's `ModelRunner` owns that thread in the engine).
//!
//! - [`queue`]: the source trait and the bounded queue.
//! - [`order`]: results back in window order per job.

pub mod order;
pub mod queue;

pub use order::{Delivered, Reorder};
pub use queue::{AdmissionSource, JobWindow, PushError, WindowQueue};

use std::time::Duration;

use crate::encoder::BATCH_CLASSES;
use crate::lane::{Gate, LaneDevice, LaneError, LaneWindow, WhisperLane};

/// Where a window came from, carried through the lane as its tag.
#[derive(Debug)]
pub struct Origin<T> {
    job: u64,
    index: u32,
    last: bool,
    tag: T,
}

/// The largest preferred batch size (a captured encoder class) not above `available`.
#[must_use]
pub fn preferred_take(available: usize) -> usize {
    BATCH_CLASSES
        .iter()
        .copied()
        .take_while(|c| *c <= available)
        .last()
        .unwrap_or(0)
}

/// Decodes windows from a source through a lane.
pub struct Transcriber<D, S, T> {
    lane: WhisperLane<D, Origin<T>>,
    source: S,
    order: Reorder<T>,
}

impl<D, S, T> std::fmt::Debug for Transcriber<D, S, T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Transcriber").finish_non_exhaustive()
    }
}

impl<D: LaneDevice, S: AdmissionSource<T>, T> Transcriber<D, S, T> {
    /// A pipeline over `lane` taking windows from `source`.
    pub fn new(lane: WhisperLane<D, Origin<T>>, source: S) -> Self {
        Self {
            lane,
            source,
            order: Reorder::default(),
        }
    }

    /// The lane.
    pub fn lane(&self) -> &WhisperLane<D, Origin<T>> {
        &self.lane
    }

    /// Whether every window taken has been delivered and the source has nothing waiting.
    pub fn is_idle(&self) -> bool {
        self.lane.is_idle() && self.source.waiting() == 0 && self.order.open_jobs() == 0
    }

    /// One round: admits a preferred batch into free groups, advances the lane once, and
    /// returns the results now in order. A window the lane refuses fails alone.
    ///
    /// # Errors
    ///
    /// A device failure (see [`WhisperLane::advance`]).
    pub fn step(&mut self, gate: &mut impl Gate) -> Result<Vec<Delivered<T>>, LaneError> {
        let n = preferred_take(self.lane.free_groups().min(self.source.waiting()));
        for jw in self.source.take(n) {
            let window = LaneWindow {
                input: jw.window.input,
                prompt: jw.window.prompt,
                search: jw.window.search,
                align: jw.window.align,
                capture: false,
                tag: Origin {
                    job: jw.job,
                    index: jw.index,
                    last: jw.last,
                    tag: jw.window.tag,
                },
            };
            if let Err(rejected) = self.lane.admit(window) {
                let Origin {
                    job,
                    index,
                    last,
                    tag,
                } = rejected.window.tag;
                let result = Err(rejected.error);
                self.order.push(
                    Delivered {
                        job,
                        index,
                        tag,
                        result,
                        alignment: None,
                        capture: None,
                    },
                    last,
                );
            }
        }
        for done in self.lane.advance(gate)?.finished {
            let Origin {
                job,
                index,
                last,
                tag,
            } = done.tag;
            self.order.push(
                Delivered {
                    job,
                    index,
                    tag,
                    result: done.result,
                    alignment: done.alignment,
                    capture: done.capture,
                },
                last,
            );
        }
        Ok(self.order.drain())
    }

    /// Runs until the source is closed and every window is delivered, handing each result to
    /// `sink` in its job's order. With nothing to do it waits on the source, at most `idle`
    /// at a time. A gate that refuses is expected to block until it may open, as the engine's
    /// `gate.checkpoint()` does; this loop does not wait on it.
    ///
    /// # Errors
    ///
    /// A device failure.
    pub fn run(
        &mut self,
        gate: &mut impl Gate,
        idle: Duration,
        mut sink: impl FnMut(Delivered<T>),
    ) -> Result<(), LaneError> {
        loop {
            let delivered = self.step(gate)?;
            delivered.into_iter().for_each(&mut sink);
            if self.lane.is_idle() && self.source.waiting() == 0 {
                if self.source.is_closed() {
                    return Ok(());
                }
                self.source.wait(idle);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn batches_are_the_largest_captured_class_that_fits() {
        let got: Vec<usize> = [0, 1, 2, 3, 5, 8, 15, 40].map(preferred_take).to_vec();
        assert_eq!(got, [0, 1, 2, 2, 4, 8, 8, 16]);
    }
}
