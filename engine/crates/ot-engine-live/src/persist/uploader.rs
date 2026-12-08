//! The pending queue and the uploader: one task per session PUTs complete segments in time
//! order, while the socket reader only appends to a bounded queue.
//!
//! - **Bounded.** The queue holds at most `max_pending_samples` of audio, counting the segment
//!   being written. When a new segment would pass it, the **oldest queued** segment is dropped
//!   and becomes a hole: the newest audio is worth more to a user who is still talking. The
//!   segment being written is never dropped (its object may already exist).
//! - **Retries.** `object_store` retries each request itself (`RetryConfig`); a segment that
//!   still fails is tried again up to `segment_retries` times with a doubling backoff, then
//!   becomes a hole. It stays at the front meanwhile, so segments resolve in time order and the
//!   stream hash is computed as they resolve, with nothing held back.
//! - **No overwrite.** Each PUT is `PutMode::Create` (`If-None-Match: *`). A key that already
//!   exists, or a refusal (permissions, a mode the store lacks), is not retried: the span is a
//!   hole and counted.
//! - **Events.** `degraded{archive_delayed}` once pending passes `delayed_after_samples`, then
//!   `recovered{archive_delayed}` once it has drained to one segment (the hysteresis keeps the
//!   pair from flapping), and again on the next build-up;
//!   `degraded{archive_lost}` (with the span) the first time a segment is dropped.
//!
//! Docs: <https://docs.rs/object_store/0.14.2/object_store/enum.PutMode.html>,
//! <https://docs.rs/object_store/0.14.2/object_store/struct.RetryConfig.html>,
//! <https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html>,
//! <https://docs.rs/tokio/1.54.1/tokio/sync/struct.Notify.html> (a `notify_one` with no waiter
//! stores a permit, so a wake-up is never lost).

use std::collections::VecDeque;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use bytes::Bytes;
use object_store::path::Path as ObjectPath;
use object_store::{ObjectStore, PutMode, PutPayload};
use sha2::{Digest, Sha256};
use tokio::sync::Notify;
use tokio_util::sync::CancellationToken;

use super::segment_key;
use super::segmenter::Piece;
use crate::clock::SessionTime;
use crate::parts::{ArchiveHole, ArchiveOutcome};
use crate::protocol::{DegradedWhat, ServerEvent};
use crate::sink::EventSink;

/// The longest wait between two tries of one segment.
const MAX_BACKOFF: Duration = Duration::from_secs(15);

/// The queue's limits, in samples.
#[derive(Debug, Clone, Copy)]
pub(super) struct Limits {
    pub(super) segment_samples: u64,
    pub(super) max_pending_samples: u64,
    pub(super) delayed_after_samples: u64,
}

#[derive(Debug)]
enum Entry {
    Pcm { first: u64, pcm: Bytes },
    Hole { first: u64, samples: u64 },
}

const fn samples_of(pcm: &Bytes) -> u64 {
    (pcm.len() / 2) as u64
}

#[derive(Debug, Default)]
struct State {
    entries: VecDeque<Entry>,
    /// Samples of the `Pcm` entries queued.
    queued: u64,
    /// Samples of the segment being written.
    in_flight: u64,
    /// The end of the audio received, for the events' session time.
    end: u64,
    closed: bool,
    delayed: bool,
    lost_reported: bool,
}

impl State {
    fn pending(&self) -> u64 {
        self.queued + self.in_flight
    }
}

/// What the session and the uploader share.
#[derive(Debug)]
pub(super) struct Pending {
    state: Mutex<State>,
    wake: Notify,
    sink: EventSink,
    limits: Limits,
}

/// What [`Pending::take`] found.
enum Taken {
    Entry(Entry),
    Empty,
    Closed,
}

impl Pending {
    pub(super) fn new(sink: EventSink, limits: Limits) -> Self {
        Self {
            state: Mutex::new(State::default()),
            wake: Notify::new(),
            sink,
            limits,
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Queues a piece from the segmenter. Never waits on the store.
    pub(super) fn push(&self, piece: Piece) {
        let mut events = Vec::new();
        {
            let mut st = self.lock();
            match piece {
                Piece::Pcm { first, pcm } => {
                    let n = samples_of(&pcm);
                    st.end = st.end.max(first + n);
                    st.queued += n;
                    st.entries.push_back(Entry::Pcm { first, pcm });
                }
                Piece::Gap { first, samples } => {
                    st.end = st.end.max(first + samples);
                    st.entries.push_back(Entry::Hole { first, samples });
                }
            }
            while st.pending() > self.limits.max_pending_samples {
                let Some(hole) = drop_oldest(&mut st) else {
                    break;
                };
                events.extend(self.lost(&mut st, hole));
            }
            if !st.delayed && st.pending() > self.limits.delayed_after_samples {
                st.delayed = true;
                events.push(degraded(DegradedWhat::ArchiveDelayed, None, st.end));
            }
        }
        self.wake.notify_one();
        self.emit(events);
    }

    /// The session is over (or gone): the uploader drains what is queued, then ends.
    pub(super) fn close(&self) {
        self.lock().closed = true;
        self.wake.notify_one();
    }

    fn take(&self) -> Taken {
        let mut st = self.lock();
        match st.entries.pop_front() {
            Some(e) => {
                if let Entry::Pcm { pcm, .. } = &e {
                    let n = samples_of(pcm);
                    st.queued -= n;
                    st.in_flight = n;
                }
                Taken::Entry(e)
            }
            None if st.closed => Taken::Closed,
            None => Taken::Empty,
        }
    }

    /// The segment being written was settled (written or a hole).
    fn settled(&self, lost: Option<ArchiveHole>) {
        let events = {
            let mut st = self.lock();
            st.in_flight = 0;
            let mut events: Vec<(ServerEvent, SessionTime)> = Vec::new();
            if st.delayed && st.pending() <= self.limits.segment_samples {
                st.delayed = false;
                events.push((
                    ServerEvent::Recovered {
                        what: DegradedWhat::ArchiveDelayed,
                    },
                    SessionTime::from_sample(st.end),
                ));
            }
            events.extend(lost.and_then(|h| self.lost(&mut st, h)));
            events
        };
        self.emit(events);
    }

    /// Everything still queued, as holes (the drain deadline passed, or the session was revoked).
    fn give_up(&self) -> Vec<Entry> {
        let mut st = self.lock();
        st.queued = 0;
        st.in_flight = 0;
        st.entries.drain(..).collect()
    }

    /// `archive_lost`, the first time only.
    fn lost(&self, st: &mut State, hole: ArchiveHole) -> Option<(ServerEvent, SessionTime)> {
        if std::mem::replace(&mut st.lost_reported, true) {
            return None;
        }
        Some(degraded(DegradedWhat::ArchiveLost, Some(hole), st.end))
    }

    fn emit(&self, events: impl IntoIterator<Item = (ServerEvent, SessionTime)>) {
        for (event, at) in events {
            self.sink.emit(event, at);
        }
    }
}

/// Turns the oldest queued segment into a hole; `None` when none is queued.
fn drop_oldest(st: &mut State) -> Option<ArchiveHole> {
    let entry = st
        .entries
        .iter_mut()
        .find(|e| matches!(e, Entry::Pcm { .. }))?;
    let Entry::Pcm { first, pcm } = entry else {
        return None;
    };
    let hole = ArchiveHole {
        first_sample: *first,
        samples: samples_of(pcm),
    };
    st.queued -= hole.samples;
    *entry = Entry::Hole {
        first: hole.first_sample,
        samples: hole.samples,
    };
    Some(hole)
}

fn degraded(what: DegradedWhat, span: Option<ArchiveHole>, end: u64) -> (ServerEvent, SessionTime) {
    let seconds = |s: u64| SessionTime::from_sample(s).seconds();
    (
        ServerEvent::Degraded {
            what,
            from: span.map(|h| seconds(h.first_sample)),
            to: span.map(|h| seconds(h.first_sample + h.samples)),
        },
        SessionTime::from_sample(end),
    )
}

/// Silence hashed in place of a hole, a block at a time.
static ZEROS: [u8; 64 * 1024] = [0; 64 * 1024];

/// The outcome as segments settle, in time order.
struct Tally {
    prefix: String,
    hash: Sha256,
    cursor: u64,
    segments: u32,
    holes: Vec<ArchiveHole>,
}

impl Tally {
    fn written(&mut self, first: u64, pcm: &[u8]) {
        debug_assert_eq!(first, self.cursor, "segments settle in time order");
        self.hash.update(pcm);
        self.cursor = first + (pcm.len() / 2) as u64;
        self.segments += 1;
    }

    fn hole(&mut self, first: u64, samples: u64) {
        debug_assert_eq!(first, self.cursor, "segments settle in time order");
        let mut left = samples.saturating_mul(2);
        while left > 0 {
            let n = usize::try_from(left).unwrap_or(usize::MAX).min(ZEROS.len());
            self.hash.update(&ZEROS[..n]);
            left -= n as u64;
        }
        self.cursor = first + samples;
        match self.holes.last_mut() {
            Some(h) if h.first_sample + h.samples == first => h.samples += samples,
            _ => self.holes.push(ArchiveHole {
                first_sample: first,
                samples,
            }),
        }
    }

    fn finish(self) -> ArchiveOutcome {
        ArchiveOutcome {
            object_prefix: self.prefix,
            total_samples: self.cursor,
            segments: self.segments,
            pcm_sha256: self
                .hash
                .finalize()
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect(),
            complete: self.holes.is_empty(),
            holes: self.holes,
        }
    }
}

/// What the uploader needs besides the queue.
pub(super) struct Uploader {
    pub(super) store: Arc<dyn ObjectStore>,
    pub(super) file_uuid: String,
    pub(super) prefix: String,
    pub(super) retries: u32,
    pub(super) backoff: Duration,
}

enum Put {
    Written,
    Failed,
    Stopped,
}

impl Uploader {
    /// Writes every queued segment until the queue is closed and empty, or `stop` is cancelled;
    /// then reports what the store holds.
    pub(super) async fn run(
        self,
        pending: Arc<Pending>,
        stop: CancellationToken,
    ) -> ArchiveOutcome {
        let mut tally = Tally {
            prefix: self.prefix.clone(),
            hash: Sha256::new(),
            cursor: 0,
            segments: 0,
            holes: Vec::new(),
        };
        loop {
            let entry = match pending.take() {
                Taken::Entry(e) => e,
                Taken::Closed => break,
                Taken::Empty => {
                    tokio::select! {
                        biased;
                        () = stop.cancelled() => break,
                        () = pending.wake.notified() => continue,
                    }
                }
            };
            match entry {
                Entry::Hole { first, samples } => tally.hole(first, samples),
                Entry::Pcm { first, pcm } => match self.put(first, &pcm, &stop).await {
                    Put::Written => {
                        tally.written(first, &pcm);
                        pending.settled(None);
                    }
                    Put::Failed => {
                        let samples = samples_of(&pcm);
                        tally.hole(first, samples);
                        pending.settled(Some(ArchiveHole {
                            first_sample: first,
                            samples,
                        }));
                    }
                    Put::Stopped => {
                        tally.hole(first, samples_of(&pcm));
                        break;
                    }
                },
            }
        }
        for e in pending.give_up() {
            match e {
                Entry::Pcm { first, pcm } => tally.hole(first, samples_of(&pcm)),
                Entry::Hole { first, samples } => tally.hole(first, samples),
            }
        }
        tally.finish()
    }

    async fn put(&self, first: u64, pcm: &Bytes, stop: &CancellationToken) -> Put {
        let Some(path) =
            segment_key(&self.file_uuid, first).and_then(|k| ObjectPath::parse(k).ok())
        else {
            tracing::warn!(
                first,
                "live archive segment key out of range; recorded as a hole"
            );
            return Put::Failed;
        };
        let mut wait = self.backoff;
        for attempt in 0..=self.retries {
            let put = self.store.put_opts(
                &path,
                PutPayload::from_bytes(pcm.clone()),
                PutMode::Create.into(),
            );
            let result = tokio::select! {
                biased;
                () = stop.cancelled() => return Put::Stopped,
                r = put => r,
            };
            match result {
                Ok(_) => return Put::Written,
                Err(e) if !retryable(&e) => {
                    tracing::warn!(error = %e, key = %path, "live archive segment refused; recorded as a hole");
                    return Put::Failed;
                }
                Err(e) => {
                    tracing::warn!(error = %e, key = %path, attempt, "live archive segment failed");
                }
            }
            if attempt < self.retries {
                tokio::select! {
                    biased;
                    () = stop.cancelled() => return Put::Stopped,
                    () = tokio::time::sleep(wait) => {}
                }
                wait = (wait * 2).min(MAX_BACKOFF);
            }
        }
        tracing::warn!(key = %path, "live archive segment failed after its retries; recorded as a hole");
        Put::Failed
    }
}

/// Whether trying the same PUT again can succeed: a key that exists, a refusal or a mode the
/// store lacks cannot.
const fn retryable(e: &object_store::Error) -> bool {
    !matches!(
        e,
        object_store::Error::AlreadyExists { .. }
            | object_store::Error::Precondition { .. }
            | object_store::Error::NotImplemented { .. }
            | object_store::Error::NotSupported { .. }
            | object_store::Error::PermissionDenied { .. }
            | object_store::Error::Unauthenticated { .. }
            | object_store::Error::InvalidPath { .. }
    )
}
