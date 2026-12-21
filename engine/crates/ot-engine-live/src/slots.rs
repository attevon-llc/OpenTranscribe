//! Sequence slots: the one place live slots are counted.
//!
//! Modelled on Triton's sequence batcher with the Direct strategy: each sequence (a live
//! session, its correlation id the session uuid) owns one slot for its whole life, reserved at
//! START ([`SlotTable::reserve`]) and released at END (the [`SlotLease`] drops). Two deliberate
//! differences from Triton: there is **no backlog** — a session that finds no free slot is told
//! [`Busy`] at once and closes 1013, it never waits behind batch work — and the idle limit is
//! `live.max_session_idle_ms` of no audio from the socket, swept by [`SlotTable::sweep_idle`].
//!
//! Capacity is per engine kind (from `[live]` in the engine TOML). The table feeds
//! `CapacityReply.live_slots_free` and the `ot_engine_live_slots` gauge, and it publishes how many
//! slots are in use so the batch side can cap its launches while live is open.
//!
//! Docs: <https://github.com/triton-inference-server/server/blob/main/docs/user_guide/implicit_state_management.md#scheduling-strategies>

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use tokio::sync::watch;

/// No free slot for that kind (the caller answers `busy` and closes 1013).
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
#[error("no free live slot")]
pub struct Busy;

#[derive(Debug)]
struct Held {
    corrid: String,
    last_touch: Instant,
}

#[derive(Debug)]
struct Inner<K> {
    capacity: BTreeMap<K, u32>,
    held: BTreeMap<K, BTreeMap<u64, Held>>,
    next_id: u64,
}

impl<K: Ord + Copy> Inner<K> {
    fn in_use(&self) -> usize {
        self.held.values().map(BTreeMap::len).sum()
    }
}

/// Whether a kind's model has room on the card now ([`SlotTable::gate`]).
type Room = Arc<dyn Fn() -> bool + Send + Sync>;

/// The slot table. Cheap to clone; every clone is the same table.
pub struct SlotTable<K> {
    inner: Arc<Mutex<Inner<K>>>,
    in_use: Arc<watch::Sender<usize>>,
    idle: Duration,
    rooms: Arc<Mutex<BTreeMap<K, Room>>>,
}

impl<K: std::fmt::Debug> std::fmt::Debug for SlotTable<K> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SlotTable")
            .field("inner", &self.inner)
            .field("idle", &self.idle)
            .finish_non_exhaustive()
    }
}

impl<K> Clone for SlotTable<K> {
    fn clone(&self) -> Self {
        Self {
            inner: Arc::clone(&self.inner),
            in_use: Arc::clone(&self.in_use),
            idle: self.idle,
            rooms: Arc::clone(&self.rooms),
        }
    }
}

/// One occupied slot. Dropping it frees the slot.
#[derive(Debug)]
pub struct SlotLease<K: Ord + Copy> {
    table: SlotTable<K>,
    kind: K,
    id: u64,
}

impl<K: Ord + Copy> SlotLease<K> {
    /// Whether the slot is still held (`false` after [`SlotTable::sweep_idle`] took it).
    #[must_use]
    pub fn is_held(&self) -> bool {
        self.table
            .lock()
            .held
            .get(&self.kind)
            .is_some_and(|m| m.contains_key(&self.id))
    }
}

impl<K: Ord + Copy> Drop for SlotLease<K> {
    fn drop(&mut self) {
        let mut inner = self.table.lock();
        if let Some(m) = inner.held.get_mut(&self.kind) {
            m.remove(&self.id);
        }
        let n = inner.in_use();
        drop(inner);
        self.table.in_use.send_replace(n);
    }
}

impl<K: Ord + Copy> SlotTable<K> {
    /// A table with `capacity` slots per kind; a kind not listed has none.
    #[must_use]
    pub fn new(capacity: impl IntoIterator<Item = (K, u32)>, idle: Duration) -> Self {
        Self {
            inner: Arc::new(Mutex::new(Inner {
                capacity: capacity.into_iter().collect(),
                held: BTreeMap::new(),
                next_id: 0,
            })),
            in_use: Arc::new(watch::Sender::new(0)),
            idle,
            rooms: Arc::default(),
        }
    }

    /// Makes `kind`'s slots depend on its model having room on the card (`room`): while it has
    /// none, the kind has no free slot and a reservation is [`Busy`], so a session is placed on
    /// another kind (live captions on the offline model) instead of waiting for room. `room` is
    /// asked outside the table's lock.
    pub fn gate(&self, kind: K, room: impl Fn() -> bool + Send + Sync + 'static) {
        self.rooms
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .insert(kind, Arc::new(room));
    }

    /// Whether `kind`'s model has room, `true` for an ungated kind.
    fn has_room(&self, kind: K) -> bool {
        let room = self
            .rooms
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .get(&kind)
            .cloned();
        room.is_none_or(|room| room())
    }

    /// START: reserves a slot of `kind` for the sequence `corrid`, never waiting.
    ///
    /// # Errors
    ///
    /// [`Busy`] when every slot of that kind is held, or its model has no room ([`Self::gate`]).
    pub fn reserve(&self, kind: K, corrid: &str, now: Instant) -> Result<SlotLease<K>, Busy> {
        if !self.has_room(kind) {
            return Err(Busy);
        }
        let mut inner = self.lock();
        let cap = inner.capacity.get(&kind).copied().unwrap_or(0);
        let id = inner.next_id;
        let held = inner.held.entry(kind).or_default();
        if held.len() >= cap as usize {
            return Err(Busy);
        }
        held.insert(
            id,
            Held {
                corrid: corrid.to_owned(),
                last_touch: now,
            },
        );
        inner.next_id += 1;
        let n = inner.in_use();
        drop(inner);
        self.in_use.send_replace(n);
        Ok(SlotLease {
            table: self.clone(),
            kind,
            id,
        })
    }

    /// Marks the sequence active (a frame arrived) at `now`.
    pub fn touch(&self, lease: &SlotLease<K>, now: Instant) {
        if let Some(h) = self
            .lock()
            .held
            .get_mut(&lease.kind)
            .and_then(|m| m.get_mut(&lease.id))
        {
            h.last_touch = now;
        }
    }

    /// Frees every slot not touched for the idle limit; returns their correlation ids. The
    /// sessions holding them see [`SlotLease::is_held`] turn false and end `idle`.
    pub fn sweep_idle(&self, now: Instant) -> Vec<String> {
        let mut inner = self.lock();
        let mut swept = Vec::new();
        for m in inner.held.values_mut() {
            m.retain(|_, h| {
                let keep = now.saturating_duration_since(h.last_touch) < self.idle;
                if !keep {
                    swept.push(std::mem::take(&mut h.corrid));
                }
                keep
            });
        }
        let n = inner.in_use();
        drop(inner);
        if !swept.is_empty() {
            self.in_use.send_replace(n);
        }
        swept
    }

    /// Slots configured for `kind`.
    #[must_use]
    pub fn capacity(&self, kind: K) -> u32 {
        self.lock().capacity.get(&kind).copied().unwrap_or(0)
    }

    /// Free slots of `kind`.
    #[must_use]
    pub fn free(&self, kind: K) -> u32 {
        if !self.has_room(kind) {
            return 0;
        }
        let inner = self.lock();
        let cap = inner.capacity.get(&kind).copied().unwrap_or(0);
        let used = inner.held.get(&kind).map_or(0, BTreeMap::len);
        cap.saturating_sub(u32::try_from(used).unwrap_or(u32::MAX))
    }

    /// `(kind, held, capacity)` for every kind with capacity.
    #[must_use]
    pub(crate) fn snapshot(&self) -> Vec<(K, u32, u32)> {
        let inner = self.lock();
        inner
            .capacity
            .iter()
            .map(|(k, cap)| {
                let used = inner.held.get(k).map_or(0, BTreeMap::len);
                (*k, u32::try_from(used).unwrap_or(u32::MAX), *cap)
            })
            .collect()
    }

    /// Free slots over every kind (`CapacityReply.live_slots_free`).
    #[must_use]
    pub fn free_total(&self) -> u32 {
        let kinds: Vec<K> = self.lock().capacity.keys().copied().collect();
        kinds.into_iter().map(|k| self.free(k)).sum()
    }

    /// Slots in use over every kind; changes on every reserve, release and sweep. While it is
    /// above zero a live session is open.
    #[must_use]
    pub fn subscribe_in_use(&self) -> watch::Receiver<usize> {
        self.in_use.subscribe()
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Inner<K>> {
        self.inner.lock().unwrap_or_else(PoisonError::into_inner)
    }
}
