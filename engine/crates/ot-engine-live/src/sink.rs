//! The outbound event channel of one session (§3.4 flow control).
//!
//! Bounded at 256 events. When it is full a new event first evicts the **oldest `partial`**
//! (a newer partial replaces it anyway). `final` and speaker events are never dropped: if no
//! partial can make room they are queued past the bound, up to a hard limit, and the sink
//! records since when it has been over the bound; the session closes 4408 (`client_lost`) once
//! that lasts 10 s or the hard limit is reached. A `partial` that finds no room is dropped.
//!
//! Every part (ASR, diarizer, matcher threads) emits through a clone; the sink assigns `seq`,
//! so `seq` is strictly increasing in the order the client receives events.
//!
//! Docs: <https://docs.rs/tokio/1.54.1/tokio/sync/struct.Notify.html> (`notify_one` from any
//! thread stores a permit, so a wake-up is never lost).

use std::collections::VecDeque;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Instant;

use tokio::sync::Notify;

use crate::clock::SessionTime;
use crate::latency::LatencyProbe;
use crate::protocol::{ServerEvent, ServerFrame};
use crate::segments::{FinalSegment, SegmentLog};

/// Events queued before a new one evicts the oldest partial.
pub const CAPACITY: usize = 256;
/// Events queued at most; reaching it ends the session `client_lost`.
pub const HARD_LIMIT: usize = 4 * CAPACITY;

#[derive(Debug, Default)]
struct Queue {
    frames: VecDeque<ServerFrame>,
    next_seq: u64,
    over_since: Option<Instant>,
    partials_dropped: u64,
    final_words: u64,
    closed: bool,
    log: SegmentLog,
    probe: Option<LatencyProbe>,
}

/// The sending side, shared by every part of a session.
#[derive(Debug, Clone, Default)]
pub struct EventSink {
    q: Arc<Mutex<Queue>>,
    wake: Arc<Notify>,
}

/// Outcome of [`EventSink::emit`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Emitted {
    /// Queued.
    Queued,
    /// A `partial` with no room; dropped.
    DroppedPartial,
    /// The session is over; ignored.
    Closed,
}

impl EventSink {
    /// A new, empty sink.
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// Queues `event` stamped at session time `at`.
    pub fn emit(&self, event: ServerEvent, at: SessionTime) -> Emitted {
        self.emit_at(event, at, Instant::now())
    }

    /// [`Self::emit`] with an explicit wall time (tests).
    /// A `final` leaves with the speakers of its settled words (`segments::SegmentLog::label`).
    pub fn emit_at(&self, mut event: ServerEvent, at: SessionTime, now: Instant) -> Emitted {
        let mut q = self.lock();
        if q.closed {
            return Emitted::Closed;
        }
        if q.frames.len() >= CAPACITY {
            if let Some(i) = q.frames.iter().position(|f| f.event.droppable()) {
                q.frames.remove(i);
                q.partials_dropped += 1;
            } else if event.droppable() {
                q.partials_dropped += 1;
                return Emitted::DroppedPartial;
            }
        }
        if let ServerEvent::Final { words, .. } = &event {
            q.final_words += words.len() as u64;
        }
        q.log.label(&mut event);
        q.log.record(&event);
        if let Some(probe) = q.probe.as_mut() {
            probe.observe(&event, now);
        }
        let seq = q.next_seq;
        q.next_seq += 1;
        q.frames.push_back(ServerFrame {
            seq,
            t: at.seconds(),
            event,
        });
        if q.frames.len() > CAPACITY {
            q.over_since.get_or_insert(now);
        }
        drop(q);
        self.wake.notify_one();
        Emitted::Queued
    }

    /// Measures every event queued from now on against the arrival of its audio
    /// ([`LatencyProbe`]); a partial dropped for lack of room is not measured.
    pub(crate) fn measure(&self, probe: LatencyProbe) {
        self.lock().probe = Some(probe);
    }

    /// Takes every queued frame (the socket writer).
    #[must_use]
    pub fn drain(&self) -> Vec<ServerFrame> {
        let mut q = self.lock();
        q.over_since = None;
        q.frames.drain(..).collect()
    }

    /// Waits until something is queued.
    pub(crate) async fn ready(&self) {
        self.wake.notified().await;
    }

    /// Since when the queue has been over [`CAPACITY`] (writer stalled), and whether it reached
    /// [`HARD_LIMIT`].
    #[must_use]
    pub fn stalled(&self) -> (Option<Instant>, bool) {
        let q = self.lock();
        (q.over_since, q.frames.len() >= HARD_LIMIT)
    }

    /// The finished segments no checkpoint carried yet, at session time `now`; they are in
    /// flight until [`Self::ack_checkpoint`] (`segments::SegmentLog::take_checkpoint`).
    #[must_use]
    pub(crate) fn take_checkpoint(&self, now: SessionTime) -> Vec<FinalSegment> {
        self.lock().log.take_checkpoint(now.seconds())
    }

    /// The session's diarizer has settled its turns up to session second `t`
    /// (`f64::INFINITY` once it has finished): words that end by then get their speakers. A
    /// diarizer reports `0.0` when it opens, so words wait for it from the start.
    pub(crate) fn diarized_to(&self, t: f64) {
        self.lock().log.diarized_to(t);
    }

    /// The API stored the checkpoint in flight.
    pub(crate) fn ack_checkpoint(&self) {
        self.lock().log.ack_checkpoint();
    }

    /// The segments `SessionEnded` carries, speaker relabels applied (the relabel rule in
    /// `segments`).
    #[must_use]
    pub(crate) fn tail_segments(&self) -> Vec<FinalSegment> {
        self.lock().log.tail()
    }

    /// Partials dropped so far.
    #[must_use]
    pub fn partials_dropped(&self) -> u64 {
        self.lock().partials_dropped
    }

    /// Words sent in `final` events so far.
    #[must_use]
    pub(crate) fn final_words(&self) -> u64 {
        self.lock().final_words
    }

    /// Stops accepting events (the session ended); queued ones can still be drained.
    pub fn close(&self) {
        self.lock().closed = true;
        self.wake.notify_one();
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Queue> {
        self.q.lock().unwrap_or_else(PoisonError::into_inner)
    }
}
