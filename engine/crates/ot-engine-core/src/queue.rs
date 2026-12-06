//! `ClassQueue<T>`: the one bounded queue with the engine's ordering.
//!
//! Used by the job queue and by every model batcher (L1-E now; L2-C and L4-B later), so the
//! ordering rule exists once. Pop order [MP §3.5], wave-1 plan §5.4:
//!
//! 1. `Live` first, always (a live tick never waits behind batch work).
//! 2. **Backfill minimum share**: when backfill has work and its share of the audio-seconds
//!    served over the last [`QueueConfig::share_window`] pops is below
//!    [`QueueConfig::backfill_min_share`], the next pop is a backfill item.
//! 3. Otherwise strict class priority: `Interactive > Bulk > Backfill`.
//! 4. Inside a class, round-robin over [`FairnessKey`]s; FIFO inside a key.
//!
//! Each class holds at most [`QueueConfig::max_queue_size`] items: a push beyond that returns
//! the item in [`QueueFull`] (Triton's `max_queue_size` with `timeout_action = reject`,
//! `docs/user_guide/batcher.md`). The state sits behind one `std::sync::Mutex` that is never
//! held across an `.await`; waiting poppers use `tokio::sync::Notify` with the documented
//! `enable()` pattern, which makes [`ClassQueue::pop`] cancel-safe.

use std::collections::{HashMap, VecDeque};
use std::fmt;
use std::sync::{Mutex, MutexGuard, PoisonError};

use tokio::sync::Notify;
use tokio::time::Instant;

use crate::class::{AudioSeconds, Class, FairnessKey};

/// Pops remembered for the backfill share (wave-1 plan §5.4: N = 200).
pub const DEFAULT_SHARE_WINDOW: usize = 200;

/// Sizing and policy of one queue.
#[derive(Debug, Clone, PartialEq)]
pub struct QueueConfig {
    /// Items each class may hold (`admission.max_queue_size`).
    pub max_queue_size: usize,
    /// Minimum share of served audio-seconds that backfill gets while it has work
    /// (`admission.backfill_min_share`, 0.0–1.0).
    pub backfill_min_share: f64,
    /// Number of recent pops the share is measured over.
    pub share_window: usize,
}

impl QueueConfig {
    /// A config with the default share window.
    #[must_use]
    pub const fn new(max_queue_size: usize, backfill_min_share: f64) -> Self {
        Self {
            max_queue_size,
            backfill_min_share,
            share_window: DEFAULT_SHARE_WINDOW,
        }
    }
}

/// An item with the facts its ordering was decided on.
#[derive(Debug)]
pub struct Queued<T> {
    /// Its admission class.
    pub class: Class,
    /// Its round-robin key inside the class.
    pub key: FairnessKey,
    /// Audio-seconds it costs (the share is counted in these).
    pub cost: AudioSeconds,
    /// When it was pushed (for queue-time metrics).
    pub enqueued_at: Instant,
    /// The payload.
    pub item: T,
}

/// A push into a full class. Carries the item back to the caller.
pub struct QueueFull<T> {
    /// The class that was full.
    pub class: Class,
    /// The item that was not queued.
    pub item: T,
}

impl<T> fmt::Debug for QueueFull<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("QueueFull")
            .field("class", &self.class)
            .finish_non_exhaustive()
    }
}

impl<T> fmt::Display for QueueFull<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "the {} queue is full", self.class)
    }
}

impl<T> std::error::Error for QueueFull<T> {}

/// One class: keys in round-robin order, a FIFO per key.
struct Lane<T> {
    rotation: VecDeque<FairnessKey>,
    per_key: HashMap<FairnessKey, VecDeque<Queued<T>>>,
    len: usize,
}

impl<T> Lane<T> {
    fn new() -> Self {
        Self {
            rotation: VecDeque::new(),
            per_key: HashMap::new(),
            len: 0,
        }
    }

    fn push(&mut self, q: Queued<T>) {
        let fifo = self.per_key.entry(q.key).or_default();
        if fifo.is_empty() {
            self.rotation.push_back(q.key);
        }
        fifo.push_back(q);
        self.len += 1;
    }

    /// Takes the head of the first key (in rotation order) whose head satisfies `pred`; that
    /// key moves to the back of the rotation, the others keep their order.
    fn take_head_where(&mut self, pred: &impl Fn(&Queued<T>) -> bool) -> Option<Queued<T>> {
        let pos = self.rotation.iter().position(|k| {
            self.per_key
                .get(k)
                .and_then(VecDeque::front)
                .is_some_and(pred)
        })?;
        let key = self.rotation.remove(pos)?;
        let fifo = self.per_key.get_mut(&key)?;
        let q = fifo.pop_front()?;
        if fifo.is_empty() {
            self.per_key.remove(&key);
        } else {
            self.rotation.push_back(key);
        }
        self.len -= 1;
        Some(q)
    }

    /// Removes the first item anywhere in the lane that satisfies `pred` (no rotation).
    fn remove_where(&mut self, pred: &impl Fn(&Queued<T>) -> bool) -> Option<Queued<T>> {
        let key = *self
            .rotation
            .iter()
            .find(|k| self.per_key.get(k).is_some_and(|f| f.iter().any(pred)))?;
        let fifo = self.per_key.get_mut(&key)?;
        let idx = fifo.iter().position(pred)?;
        let q = fifo.remove(idx)?;
        if fifo.is_empty() {
            self.per_key.remove(&key);
            self.rotation.retain(|k| *k != key);
        }
        self.len -= 1;
        Some(q)
    }
}

struct State<T> {
    lanes: [Lane<T>; 4],
    window: VecDeque<(Class, f64)>,
    served: [f64; 4],
}

impl<T> State<T> {
    fn backfill_due(&self, min_share: f64) -> bool {
        if self.lanes[Class::Backfill.index()].len == 0 || min_share <= 0.0 {
            return false;
        }
        let total: f64 = self.served.iter().sum();
        if total <= 0.0 {
            return true;
        }
        self.served[Class::Backfill.index()] / total < min_share
    }

    fn record_served(&mut self, class: Class, cost: f64, window: usize) {
        self.window.push_back((class, cost));
        self.served[class.index()] += cost;
        while self.window.len() > window {
            if let Some((c, old)) = self.window.pop_front() {
                let s = &mut self.served[c.index()];
                *s = (*s - old).max(0.0);
            }
        }
    }
}

/// A bounded queue with the engine's ordering (module docs).
pub struct ClassQueue<T> {
    cfg: QueueConfig,
    state: Mutex<State<T>>,
    pushed: Notify,
}

impl<T> fmt::Debug for ClassQueue<T> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("ClassQueue")
            .field("cfg", &self.cfg)
            .finish_non_exhaustive()
    }
}

impl<T> ClassQueue<T> {
    /// An empty queue.
    #[must_use]
    pub fn new(cfg: &QueueConfig) -> Self {
        Self {
            cfg: cfg.clone(),
            state: Mutex::new(State {
                lanes: [Lane::new(), Lane::new(), Lane::new(), Lane::new()],
                window: VecDeque::with_capacity(cfg.share_window + 1),
                served: [0.0; 4],
            }),
            pushed: Notify::new(),
        }
    }

    fn lock(&self) -> MutexGuard<'_, State<T>> {
        // A panic while holding the lock cannot leave the state half-updated in a way that
        // breaks the bounds (every mutation is a single push/pop), so a poisoned lock is used.
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Queues `item`, or returns it in [`QueueFull`] when its class is at capacity.
    ///
    /// # Errors
    ///
    /// [`QueueFull`] when `class` already holds `max_queue_size` items.
    pub fn try_push(
        &self,
        class: Class,
        key: FairnessKey,
        cost: AudioSeconds,
        item: T,
    ) -> Result<(), QueueFull<T>> {
        {
            let mut st = self.lock();
            let lane = &mut st.lanes[class.index()];
            if lane.len >= self.cfg.max_queue_size {
                return Err(QueueFull { class, item });
            }
            lane.push(Queued {
                class,
                key,
                cost,
                enqueued_at: Instant::now(),
                item,
            });
        }
        self.pushed.notify_one();
        Ok(())
    }

    /// Waits for the next item in pop order. Cancel-safe: an item is removed only by the poll
    /// that returns it.
    pub async fn pop(&self) -> Queued<T> {
        self.pop_where(|_| true).await
    }

    /// Waits for the next item in pop order that `pred` accepts (an item it refuses stays
    /// queued and keeps its place). Cancel-safe as [`Self::pop`]. `pred` is evaluated again on
    /// every push; a caller whose predicate depends on outside state bounds the wait with a
    /// timeout and calls again.
    pub async fn pop_where(&self, pred: impl Fn(&Queued<T>) -> bool) -> Queued<T> {
        let notified = self.pushed.notified();
        tokio::pin!(notified);
        loop {
            notified.as_mut().enable();
            if let Some(q) = self.try_pop_where(&pred) {
                return q;
            }
            notified.as_mut().await;
            notified.set(self.pushed.notified());
        }
    }

    /// Takes the next item, in pop order, whose value satisfies `pred`, without waiting.
    ///
    /// Only the head of each key is considered, so FIFO inside a key always holds; a batcher
    /// uses this to take the next item that fits its unit without reordering the rest.
    pub fn try_pop_where(&self, pred: impl Fn(&Queued<T>) -> bool) -> Option<Queued<T>> {
        let mut st = self.lock();
        let mut order: Vec<Class> = Vec::with_capacity(5);
        order.push(Class::Live);
        if st.backfill_due(self.cfg.backfill_min_share) {
            order.push(Class::Backfill);
        }
        order.extend([Class::Interactive, Class::Bulk, Class::Backfill]);
        for class in order {
            if let Some(q) = st.lanes[class.index()].take_head_where(&pred) {
                st.record_served(class, q.cost.sanitized(), self.cfg.share_window);
                return Some(q);
            }
        }
        None
    }

    /// Removes the first queued item (any class, any position) that satisfies `pred`. Used
    /// for cancellation: the item leaves at once and is not counted as served.
    pub fn remove_where(&self, pred: impl Fn(&Queued<T>) -> bool) -> Option<Queued<T>> {
        let mut st = self.lock();
        Class::ALL
            .into_iter()
            .find_map(|c| st.lanes[c.index()].remove_where(&pred))
    }

    /// Items waiting in `class`.
    #[must_use]
    pub fn depth(&self, class: Class) -> usize {
        self.lock().lanes[class.index()].len
    }

    /// Items waiting in every class.
    #[must_use]
    pub fn len(&self) -> usize {
        self.lock().lanes.iter().map(|l| l.len).sum()
    }

    /// True when nothing waits.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}
