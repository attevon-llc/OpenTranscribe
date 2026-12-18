//! The per-session PCM ring (§3.4 flow control): fixed capacity, absolute sample indexes, one
//! arrival stamp per received frame. One writer (the socket reader), many readers (the ASR,
//! diarizer and matcher threads), each keeping its own read position.
//!
//! The reader never waits for the GPU: a consumer that falls behind reads everything pending at
//! its next tick (coalescing), and when the unread audio no longer fits, the oldest span is gone
//! for it and [`RingRead::skipped`] says which.

use std::collections::VecDeque;
use std::ops::Range;
use std::sync::{PoisonError, RwLock};
use std::time::Instant;

/// A write the ring refuses.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub enum RingError {
    /// The frame does not start where the previous one ended.
    #[error("frame starts at sample {got}, expected {expected}")]
    Discontinuous {
        /// The ring's end.
        expected: u64,
        /// The frame's first sample index.
        got: u64,
    },
}

/// What a reader got.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RingRead {
    /// Absolute index of `samples[0]`.
    pub start: u64,
    /// The samples, oldest first.
    pub samples: Vec<i16>,
    /// The span the reader asked for that was overwritten before it read it.
    pub skipped: Option<Range<u64>>,
}

#[derive(Debug)]
struct Inner {
    buf: Box<[i16]>,
    end: u64,
    stamps: VecDeque<(u64, Instant)>,
}

/// The ring. Shared as `Arc<PcmRing>`.
#[derive(Debug)]
pub struct PcmRing {
    inner: RwLock<Inner>,
}

impl PcmRing {
    /// A ring holding `capacity` samples (`live.ring_s` × 16 000); at least one.
    #[must_use]
    pub fn new(capacity: usize) -> Self {
        Self {
            inner: RwLock::new(Inner {
                buf: vec![0; capacity.max(1)].into_boxed_slice(),
                end: 0,
                stamps: VecDeque::new(),
            }),
        }
    }

    /// Capacity in samples.
    #[must_use]
    pub(crate) fn capacity(&self) -> usize {
        self.read_lock().buf.len()
    }

    /// One past the newest sample.
    #[must_use]
    pub fn end(&self) -> u64 {
        self.read_lock().end
    }

    /// The oldest sample still held.
    #[must_use]
    pub fn oldest(&self) -> u64 {
        let inner = self.read_lock();
        oldest_of(&inner)
    }

    /// Appends a frame that arrived at `arrival`.
    ///
    /// # Errors
    ///
    /// [`RingError::Discontinuous`] when `first` is not [`Self::end`].
    pub fn write(&self, first: u64, samples: &[i16], arrival: Instant) -> Result<(), RingError> {
        let mut inner = self.inner.write().unwrap_or_else(PoisonError::into_inner);
        if first != inner.end {
            return Err(RingError::Discontinuous {
                expected: inner.end,
                got: first,
            });
        }
        let cap = inner.buf.len();
        for (i, s) in samples.iter().enumerate() {
            let at = index_in(first + i as u64, cap);
            inner.buf[at] = *s;
        }
        inner.end = first + samples.len() as u64;
        inner.stamps.push_back((first, arrival));
        let oldest = oldest_of(&inner);
        // Keep the stamp of the frame that holds `oldest`; drop the ones wholly before it.
        while inner.stamps.get(1).is_some_and(|(s, _)| *s <= oldest) {
            inner.stamps.pop_front();
        }
        Ok(())
    }

    /// Reads from `index` to the end, at most `max` samples. A reader behind
    /// [`Self::oldest`] starts at the oldest sample and gets the lost span in `skipped`.
    #[must_use]
    pub fn read_from(&self, index: u64, max: usize) -> RingRead {
        let inner = self.read_lock();
        let oldest = oldest_of(&inner);
        let start = index.clamp(oldest, inner.end);
        let skipped = (index < oldest).then_some(index..oldest);
        let len = usize::try_from(inner.end - start)
            .unwrap_or(usize::MAX)
            .min(max);
        let cap = inner.buf.len();
        let samples = (0..len as u64)
            .map(|i| inner.buf[index_in(start + i, cap)])
            .collect();
        RingRead {
            start,
            samples,
            skipped,
        }
    }

    /// When the frame holding sample `index` arrived; `None` once it left the ring or before it
    /// was written.
    #[must_use]
    pub fn arrival_of(&self, index: u64) -> Option<Instant> {
        let inner = self.read_lock();
        if index < oldest_of(&inner) || index >= inner.end {
            return None;
        }
        let pos = inner.stamps.partition_point(|(s, _)| *s <= index);
        pos.checked_sub(1)
            .and_then(|p| inner.stamps.get(p))
            .map(|(_, t)| *t)
    }

    fn read_lock(&self) -> std::sync::RwLockReadGuard<'_, Inner> {
        self.inner.read().unwrap_or_else(PoisonError::into_inner)
    }
}

fn oldest_of(inner: &Inner) -> u64 {
    inner.end.saturating_sub(inner.buf.len() as u64)
}

fn index_in(sample: u64, cap: usize) -> usize {
    // `cap` fits in u64 and the remainder is below `cap`, so it fits back in usize.
    usize::try_from(sample % cap as u64).unwrap_or(0)
}
