//! `BatcherCore<T, K>`: the per-model dynamic batcher, a pure state
//! machine over the time its caller passes in.
//!
//! **Order is not decided here.** Items wait in the [`ClassQueue`], which already orders them
//! (class, the backfill share, round-robin over `FairnessKey`, FIFO inside a key); this type only
//! decides *when* a batch leaves and *how big* it is, with the semantics of Triton's dynamic
//! batcher (`triton-inference-server/server/docs/user_guide/batcher.md`):
//!
//! - A batch of the largest `preferred_batch_sizes` entry that can be formed is sent at once; so
//!   is a batch of the cap.
//! - Otherwise the batcher waits while no item has waited longer than `max_queue_delay_us`;
//!   when the oldest item reaches it, the batch is sent as it is.
//! - A full class refuses the submission with a retry hint (`max_queue_size` with
//!   `timeout_action = REJECT`, `model_config.proto` `ModelQueuePolicy`).
//!
//! Additions for the engine: items carry a compatibility key `K` (language and task for
//! Whisper, for example), and items with different keys never share a batch. The next batch is
//! the class queue's next item among the groups that are ready, filled with the queue's next
//! items of the same key ([`ClassQueue::try_pop_where`]), so FIFO inside a fairness key holds. The
//! cap is the smallest of `max_batch`, the model's [`ClassCap`] (lowered by a refused workspace,
//! an OOM or an overrun) and, while the live gate is open, `live_open_max_batch` scaled by the
//! gate's [`LiveShare`] ([`BatcherCore::cap_at`]; the share is below whole only when the live
//! control loop of [`crate::sched`] has shrunk it).

use std::collections::{BTreeMap, HashMap};
use std::fmt;
use std::hash::Hash;
use std::sync::Arc;
use std::time::{Duration, Instant};

use ot_engine_config::{BatchingConfig, Resolvable};
use ot_engine_core::{AudioSeconds, Class, ClassQueue, FairnessKey, QueueConfig};

use crate::caps::ClassCap;

/// A batcher's settings, resolved from `[models.<id>.batching]`.
#[derive(Debug, Clone, PartialEq)]
pub struct BatcherConfig {
    /// Sizes sent as soon as they can be formed, ascending.
    pub preferred_batch_sizes: Vec<u32>,
    /// Largest batch.
    pub max_batch: u32,
    /// How long the oldest item may wait for a preferred batch.
    pub max_queue_delay: Duration,
    /// Items each class may hold.
    pub max_queue_size: usize,
    /// Largest batch while the live gate is open.
    pub live_open_max_batch: u32,
    /// `admission.backfill_min_share`, for the class queue.
    pub backfill_min_share: f64,
}

/// A batching table that cannot drive a batcher.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[non_exhaustive]
pub enum BatcherConfigError {
    /// The value waits for a measurement row.
    #[error("{key} is pending ({row})")]
    Pending {
        /// Dotted key.
        key: String,
        /// The row it waits for.
        row: String,
    },
    /// The value breaks a batcher rule.
    #[error("{key}: {message}")]
    Invalid {
        /// Dotted key.
        key: String,
        /// The rule.
        message: String,
    },
}

fn resolved<T: Clone>(key: String, v: &Resolvable<T>) -> Result<T, BatcherConfigError> {
    match v {
        Resolvable::Value(v) => Ok(v.clone()),
        Resolvable::Pending(row) => Err(BatcherConfigError::Pending {
            key,
            row: row.clone(),
        }),
    }
}

impl BatcherConfig {
    /// The settings of `models.<model>.batching`.
    ///
    /// # Errors
    ///
    /// A pending value, or sizes that break the rules the config check also applies.
    pub fn from_config(
        model: &str,
        b: &BatchingConfig,
        backfill_min_share: f64,
    ) -> Result<Self, BatcherConfigError> {
        let key = |k: &str| format!("models.{model}.batching.{k}");
        let cfg = Self {
            preferred_batch_sizes: resolved(
                key("preferred_batch_sizes"),
                &b.preferred_batch_sizes,
            )?,
            max_batch: resolved(key("max_batch"), &b.max_batch)?,
            max_queue_delay: Duration::from_micros(
                resolved(key("max_queue_delay_us"), &b.max_queue_delay_us)?.into(),
            ),
            max_queue_size: usize::try_from(b.max_queue_size).unwrap_or(usize::MAX),
            live_open_max_batch: b.live_open_max_batch,
            backfill_min_share,
        };
        cfg.validate()
            .map_err(|(k, message)| BatcherConfigError::Invalid {
                key: key(k),
                message,
            })?;
        Ok(cfg)
    }

    fn validate(&self) -> Result<(), (&'static str, String)> {
        let max = self.max_batch;
        if max == 0 {
            return Err(("max_batch", "must be at least 1".to_owned()));
        }
        if self.max_queue_size == 0 {
            return Err(("max_queue_size", "must be at least 1".to_owned()));
        }
        if !(1..=max).contains(&self.live_open_max_batch) {
            return Err((
                "live_open_max_batch",
                format!("must be between 1 and {max}"),
            ));
        }
        let p = &self.preferred_batch_sizes;
        if p.windows(2).any(|w| w[0] >= w[1]) || p.iter().any(|&s| s == 0 || s > max) {
            return Err((
                "preferred_batch_sizes",
                format!("{p:?} must be strictly ascending, each between 1 and {max}"),
            ));
        }
        Ok(())
    }
}

/// The part of `live_open_max_batch` a batch may use while the live gate is open, in thousandths.
///
/// [`LiveShare::FULL`] is the static live-open cap; the control loop of [`crate::sched`] lowers
/// it when live latency slips. It never raises a batch above `live_open_max_batch` and never
/// lowers one below a single item.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct LiveShare(u32);

impl LiveShare {
    /// All of `live_open_max_batch`.
    pub const FULL: Self = Self(1_000);

    /// `step` of `steps` (each clamped to at least 1, `step` to at most `steps`).
    pub fn of_steps(step: u32, steps: u32) -> Self {
        let steps = u64::from(steps.max(1));
        let step = u64::from(step).clamp(1, steps);
        let permille = (step * u64::from(Self::FULL.0)).div_ceil(steps);
        Self(u32::try_from(permille).unwrap_or(Self::FULL.0))
    }

    /// Thousandths of `live_open_max_batch`, 1 to 1000.
    pub(crate) const fn permille(self) -> u32 {
        self.0
    }

    /// The share of `n` items, rounded up, at least 1.
    pub fn of(self, n: u32) -> u32 {
        let items = (u64::from(n) * u64::from(self.0)).div_ceil(u64::from(Self::FULL.0));
        u32::try_from(items).unwrap_or(n).max(1)
    }
}

impl Default for LiveShare {
    fn default() -> Self {
        Self::FULL
    }
}

/// One item for a batcher, with what the class queue orders it by.
#[derive(Debug)]
pub struct Submission<T, K> {
    /// Admission class of its job.
    pub class: Class,
    /// Round-robin key of its job's owner.
    pub fairness: FairnessKey,
    /// Audio seconds it covers (the backfill share is counted in these).
    pub cost: AudioSeconds,
    /// Compatibility key: items with different keys never share a batch.
    pub key: K,
    /// The payload.
    pub item: T,
}

/// A submission refused because its class is full. Carries the item back.
pub struct Busy<T> {
    /// When a retry may succeed.
    pub retry_after: Duration,
    /// The item that was not queued.
    pub item: T,
}

impl<T> fmt::Debug for Busy<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Busy")
            .field("retry_after", &self.retry_after)
            .finish_non_exhaustive()
    }
}

/// One item of a batch, with the facts the metrics need.
#[derive(Debug)]
pub struct BatchItem<T> {
    /// The payload.
    pub item: T,
    /// Its class (`ot_engine_model_queue_seconds{class}`).
    pub class: Class,
    /// How long it waited in the batcher.
    pub queued: Duration,
}

/// Items that run together; they all have the same compatibility key.
#[derive(Debug)]
pub struct Batch<T, K> {
    /// Their compatibility key.
    pub key: K,
    /// The items, in class-queue order.
    pub items: Vec<BatchItem<T>>,
}

/// What the batcher wants next.
#[derive(Debug)]
pub enum Poll<T, K> {
    /// Run this batch now.
    Ready(Batch<T, K>),
    /// Nothing is due before this time (unless an item arrives).
    WaitUntil(Instant),
    /// Nothing is queued.
    Empty,
    /// Items are queued, but the executor admits none of their classes now
    /// ([`BatcherCore::admitting`]); poll again when it frees room.
    Held,
}

#[derive(Debug)]
struct Entry<T, K> {
    key: K,
    seq: u64,
    arrived: Instant,
    item: T,
}

/// The per-model dynamic batcher (module docs).
pub struct BatcherCore<T, K> {
    cfg: BatcherConfig,
    queue: ClassQueue<Entry<T, K>>,
    /// Per compatibility key, the arrival times of its queued items by sequence number.
    groups: HashMap<K, BTreeMap<u64, Instant>>,
    next_seq: u64,
    cap: ClassCap,
    last_exec: Duration,
    /// Which classes the executor has room for now ([`BatcherCore::admitting`]).
    admits: Option<Admits>,
}

/// A class predicate shared with the runner's thread.
type Admits = Arc<dyn Fn(Class) -> bool + Send + Sync>;

impl<T, K> fmt::Debug for BatcherCore<T, K> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("BatcherCore")
            .field("cfg", &self.cfg)
            .field("queued", &self.queue.len())
            .finish_non_exhaustive()
    }
}

/// Retry hints are never longer than this.
const MAX_RETRY: Duration = Duration::from_secs(60);

impl<T, K: Clone + Eq + Hash> BatcherCore<T, K> {
    /// An empty batcher whose batches never exceed `cap`.
    pub fn new(cfg: BatcherConfig, cap: ClassCap) -> Self {
        let queue = ClassQueue::new(&QueueConfig::new(
            cfg.max_queue_size,
            cfg.backfill_min_share,
        ));
        Self {
            cfg,
            queue,
            groups: HashMap::new(),
            next_seq: 0,
            cap,
            last_exec: Duration::ZERO,
            admits: None,
        }
    }

    /// Items waiting.
    pub(crate) fn len(&self) -> usize {
        self.queue.len()
    }

    /// True when nothing waits.
    pub fn is_empty(&self) -> bool {
        self.queue.is_empty()
    }

    /// The largest batch now.
    pub fn cap(&self, live_open: bool) -> u32 {
        let mut cap = self.cfg.max_batch.min(self.cap.get()).max(1);
        if live_open {
            cap = cap.min(self.cfg.live_open_max_batch);
        }
        cap
    }

    /// The largest batch now, with the live control loop's `share` of `live_open_max_batch`
    /// applied while the gate is open.
    pub fn cap_at(&self, live_open: bool, share: LiveShare) -> u32 {
        let cap = self.cap(live_open);
        if live_open {
            cap.min(share.of(self.cfg.live_open_max_batch))
        } else {
            cap
        }
    }

    /// How long the last batch took; it sizes the retry hint of a refused submission.
    pub fn record_exec(&mut self, took: Duration) {
        self.last_exec = took;
    }

    /// Queue a submission, or refuse it when its class is full.
    ///
    /// # Errors
    ///
    /// [`Busy`] with the item and a retry hint.
    pub fn submit(&mut self, s: Submission<T, K>, now: Instant) -> Result<(), Busy<T>> {
        let seq = self.next_seq;
        let entry = Entry {
            key: s.key.clone(),
            seq,
            arrived: now,
            item: s.item,
        };
        match self.queue.try_push(s.class, s.fairness, s.cost, entry) {
            Ok(()) => {
                self.next_seq += 1;
                self.groups.entry(s.key).or_default().insert(seq, now);
                Ok(())
            }
            Err(full) => Err(Busy {
                retry_after: self.retry_hint(),
                item: full.item.item,
            }),
        }
    }

    /// The next batch if one is due at `now`, else when one will be.
    pub fn poll(&mut self, now: Instant, live_open: bool) -> Poll<T, K> {
        self.poll_within(now, live_open, u32::MAX)
    }

    /// [`Self::poll`] with the batch also capped at `room`, the items a continuous executor
    /// can take now (`crate::runner::Continuous::room`).
    pub(crate) fn poll_within(&mut self, now: Instant, live_open: bool, room: u32) -> Poll<T, K> {
        match self.admits.clone() {
            Some(admits) => self.poll_with(now, live_open, room, &*admits),
            None => self.poll_with(now, live_open, room, &|_| true),
        }
    }

    /// A batcher that forms batches only of items whose class `admits` accepts at that moment:
    /// an executor that bounds its work per class (the Parakeet backend keeps batch slices and
    /// live windows apart) says which classes it has room for. A refused item keeps its place;
    /// a poll that finds every queued item refused is [`Poll::Held`], and the executor wakes the
    /// runner when it frees room (`crate::runner::RunnerHandle::wake`). Draining at shutdown
    /// ([`Self::flush`]) ignores it.
    #[must_use]
    pub fn admitting(mut self, admits: impl Fn(Class) -> bool + Send + Sync + 'static) -> Self {
        self.admits = Some(Arc::new(admits));
        self
    }

    fn poll_with(
        &mut self,
        now: Instant,
        live_open: bool,
        room: u32,
        admits: &dyn Fn(Class) -> bool,
    ) -> Poll<T, K> {
        if !self.is_empty()
            && Class::ALL
                .into_iter()
                .all(|c| self.queue.depth(c) == 0 || !admits(c))
        {
            return Poll::Held;
        }
        let cap = self.cap(live_open).min(room.max(1));
        let mut ready: HashMap<K, u32> = HashMap::new();
        let mut next_deadline: Option<Instant> = None;
        for (key, arrivals) in &self.groups {
            let Some(oldest) = arrivals.values().next() else {
                continue;
            };
            let n = u32::try_from(arrivals.len()).unwrap_or(u32::MAX);
            let deadline = *oldest + self.cfg.max_queue_delay;
            if let Some(size) = self.preferred_or_cap(n, cap) {
                ready.insert(key.clone(), size);
            } else if deadline <= now {
                ready.insert(key.clone(), n.min(cap));
            } else {
                next_deadline = Some(next_deadline.map_or(deadline, |d| d.min(deadline)));
            }
        }
        if !ready.is_empty()
            && let Some(batch) = self.take(&ready, now, admits)
        {
            return Poll::Ready(batch);
        }
        // A ready group whose items all sit behind another group's in a fairness FIFO waits for
        // that group (FIFO inside a key is kept); that group has a deadline in the future.
        match next_deadline {
            Some(at) => Poll::WaitUntil(at),
            None if self.is_empty() => Poll::Empty,
            None => Poll::WaitUntil(now + self.cfg.max_queue_delay.max(Duration::from_millis(1))),
        }
    }

    /// A batch of whatever is queued, ignoring the delay: used to drain at shutdown.
    pub fn flush(&mut self, now: Instant, live_open: bool) -> Option<Batch<T, K>> {
        self.flush_within(now, live_open, u32::MAX)
    }

    /// [`Self::flush`] capped at `room` items.
    pub(crate) fn flush_within(
        &mut self,
        now: Instant,
        live_open: bool,
        room: u32,
    ) -> Option<Batch<T, K>> {
        let cap = self.cap(live_open).min(room.max(1));
        let ready: HashMap<K, u32> = self
            .groups
            .iter()
            .map(|(k, a)| {
                (
                    k.clone(),
                    u32::try_from(a.len()).unwrap_or(u32::MAX).min(cap),
                )
            })
            .collect();
        self.take(&ready, now, &|_| true)
    }

    /// Remove every queued item whose payload matches `pred` (a cancelled job), in any class.
    pub fn cancel_where(&mut self, pred: impl Fn(&T) -> bool) -> Vec<T> {
        let mut out = Vec::new();
        while let Some(q) = self.queue.remove_where(|q| pred(&q.item.item)) {
            self.forget(&q.item.key, q.item.seq);
            out.push(q.item.item);
        }
        out
    }

    /// The largest preferred size that `n` items fill under `cap`, or the cap when `n` reaches
    /// it; `None` while neither can be formed.
    fn preferred_or_cap(&self, n: u32, cap: u32) -> Option<u32> {
        let fit = n.min(cap);
        self.cfg
            .preferred_batch_sizes
            .iter()
            .rev()
            .find(|&&p| p <= fit)
            .copied()
            .or((n >= cap).then_some(cap))
    }

    /// The class queue's next admitted item among the ready groups, then up to its group's size
    /// more admitted items of the same key.
    fn take(
        &mut self,
        ready: &HashMap<K, u32>,
        now: Instant,
        admits: &dyn Fn(Class) -> bool,
    ) -> Option<Batch<T, K>> {
        let head = self
            .queue
            .try_pop_where(|q| ready.contains_key(&q.item.key) && admits(q.class))?;
        let key = head.item.key.clone();
        let size = ready.get(&key).copied().unwrap_or(1).max(1);
        let mut items = vec![head];
        while items.len() < usize::try_from(size).unwrap_or(usize::MAX) {
            match self
                .queue
                .try_pop_where(|q| q.item.key == key && admits(q.class))
            {
                Some(q) => items.push(q),
                None => break,
            }
        }
        let items = items
            .into_iter()
            .map(|q| {
                self.forget(&q.item.key, q.item.seq);
                BatchItem {
                    class: q.class,
                    queued: now.saturating_duration_since(q.item.arrived),
                    item: q.item.item,
                }
            })
            .collect();
        Some(Batch { key, items })
    }

    fn forget(&mut self, key: &K, seq: u64) {
        if let Some(arrivals) = self.groups.get_mut(key) {
            arrivals.remove(&seq);
            if arrivals.is_empty() {
                self.groups.remove(key);
            }
        }
    }

    /// Batches ahead of a new item, times what one batch takes (the last measured, at least the
    /// queue delay).
    fn retry_hint(&self) -> Duration {
        let per_batch = self
            .last_exec
            .max(self.cfg.max_queue_delay)
            .max(Duration::from_millis(1));
        let batches = self
            .queue
            .len()
            .div_ceil(usize::try_from(self.cfg.max_batch).unwrap_or(1).max(1));
        per_batch
            .saturating_mul(u32::try_from(batches).unwrap_or(u32::MAX).max(1))
            .min(MAX_RETRY)
    }
}
