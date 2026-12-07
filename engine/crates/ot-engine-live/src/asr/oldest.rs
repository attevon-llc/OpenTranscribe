//! `OldestFormer`: forms the live batch for one model family.
//!
//! Modelled on Triton's sequence batcher with the Oldest strategy: a batch holds at most one
//! request per sequence (here: per live session), taken oldest first, and it forms as soon as
//! the worker is free (`max_queue_delay_microseconds = 0`: no waiting for a fuller batch). A
//! session's own windows stay in order, so a second window waits for the next batch.
//!
//! Two deliberate differences from Triton: each request carries a deadline, and a window whose
//! deadline passed before it was dispatched is dropped and counted, because a newer partial
//! replaces it anyway, **unless** it ends an utterance: finals are delayed, never dropped.
//!
//! Docs: <https://github.com/triton-inference-server/server/blob/main/docs/user_guide/model_configuration.md#oldest>

use std::time::Instant;

#[derive(Debug)]
struct Entry<T> {
    session: u64,
    deadline: Instant,
    endpoint: bool,
    seq: u64,
    item: T,
}

/// A batch the former handed out, and what it dropped to form it.
#[derive(Debug)]
pub struct Batch<T> {
    /// The windows to decode together, oldest deadline first, as `(session, item)`.
    pub items: Vec<(u64, T)>,
    /// The windows dropped because their deadline passed, as `(session, item)`.
    pub expired: Vec<(u64, T)>,
}

/// The queue of pending windows of one family.
#[derive(Debug)]
pub struct OldestFormer<T> {
    entries: Vec<Entry<T>>,
    max_batch: usize,
    next_seq: u64,
    dropped: u64,
}

impl<T> OldestFormer<T> {
    /// An empty queue forming batches of at most `max_batch` windows (at least one).
    #[must_use]
    pub fn new(max_batch: usize) -> Self {
        Self {
            entries: Vec::new(),
            max_batch: max_batch.max(1),
            next_seq: 0,
            dropped: 0,
        }
    }

    /// Queues a window of `session`. An `endpoint` window ends an utterance and is never dropped
    /// for a late deadline.
    pub fn push(&mut self, session: u64, deadline: Instant, endpoint: bool, item: T) {
        let seq = self.next_seq;
        self.next_seq += 1;
        self.entries.push(Entry {
            session,
            deadline,
            endpoint,
            seq,
            item,
        });
    }

    /// Windows waiting.
    #[must_use]
    pub fn len(&self) -> usize {
        self.entries.len()
    }

    /// Whether nothing waits.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Windows dropped for a late deadline since the start.
    #[must_use]
    pub const fn dropped(&self) -> u64 {
        self.dropped
    }

    /// Forms the next batch at `now`: drops the expired non-endpoint windows, then takes each
    /// session's oldest window, oldest deadline first, up to `max_batch`.
    pub fn next_batch(&mut self, now: Instant) -> Batch<T> {
        let mut expired = Vec::new();
        let mut kept = Vec::new();
        for e in self.entries.drain(..) {
            if e.deadline < now && !e.endpoint {
                self.dropped += 1;
                expired.push((e.session, e.item));
            } else {
                kept.push(e);
            }
        }
        kept.sort_by_key(|e| (e.deadline, e.seq));
        let mut taken = Vec::new();
        let mut sessions = Vec::new();
        for e in kept {
            if taken.len() < self.max_batch && !sessions.contains(&e.session) {
                sessions.push(e.session);
                taken.push((e.session, e.item));
            } else {
                self.entries.push(e);
            }
        }
        Batch {
            items: taken,
            expired,
        }
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    fn at(base: Instant, ms: u64) -> Instant {
        base + Duration::from_millis(ms)
    }

    #[test]
    fn two_windows_of_one_session_never_share_a_batch() {
        let t0 = Instant::now();
        let mut f = OldestFormer::new(8);
        f.push(1, at(t0, 10), false, "first");
        f.push(1, at(t0, 20), false, "second");
        f.push(2, at(t0, 30), false, "other");
        let a = f.next_batch(t0);
        assert_eq!(a.items, [(1, "first"), (2, "other")]);
        let b = f.next_batch(t0);
        assert_eq!(b.items, [(1, "second")]);
        assert!(f.is_empty());
    }

    #[test]
    fn eight_sessions_with_a_cap_of_four_form_two_batches_in_deadline_order() {
        let t0 = Instant::now();
        let mut f = OldestFormer::new(4);
        // Pushed out of deadline order on purpose.
        for (session, ms) in [
            (5, 50),
            (1, 10),
            (7, 70),
            (3, 30),
            (2, 20),
            (8, 80),
            (4, 40),
            (6, 60),
        ] {
            f.push(session, at(t0, ms), false, session);
        }
        let first = f.next_batch(t0);
        let second = f.next_batch(t0);
        assert_eq!(
            first.items.iter().map(|i| i.0).collect::<Vec<_>>(),
            [1, 2, 3, 4]
        );
        assert_eq!(
            second.items.iter().map(|i| i.0).collect::<Vec<_>>(),
            [5, 6, 7, 8]
        );
        assert!(f.next_batch(t0).items.is_empty());
    }

    #[test]
    fn an_expired_window_is_dropped_and_counted_but_an_endpoint_window_is_not() {
        let t0 = Instant::now();
        let mut f = OldestFormer::new(4);
        f.push(1, at(t0, 10), false, "late partial");
        f.push(2, at(t0, 10), true, "late endpoint");
        f.push(3, at(t0, 500), false, "in time");
        let b = f.next_batch(at(t0, 100));
        assert_eq!(b.expired, [(1, "late partial")]);
        assert_eq!(b.items, [(2, "late endpoint"), (3, "in time")]);
        assert_eq!(f.dropped(), 1);
    }
}
