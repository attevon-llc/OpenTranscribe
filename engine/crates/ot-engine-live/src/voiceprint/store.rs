//! The indexes this engine holds, keyed by the scope Python names (`scope_key`), shared by the
//! sessions of one scope.
//!
//! **Every cache here is bounded.** Memory is capped in bytes (`cap_bytes`) and in count
//! (`max_indexes`); when a new index does not fit, the least recently used index **without an
//! open session** is evicted, and an index with an open session never is. A session that still
//! cannot get an index runs without identification (`voiceprints: off`); it is never refused.
//! The log of recent deletions (`DeleteLog`) is bounded too, and fails closed when it
//! overflows.
//!
//! **Why a delete log.** A load or a one-profile fetch is in flight when a `delete` event
//! arrives; its answer may predate the delete. Whoever fetches notes [`IndexStore::delete_seq`]
//! first and, at the moment the rows are applied, asks which profiles were deleted since: those
//! are dropped, so a deleted profile is never put back (R15). If the log has forgotten that far
//! back, the apply is refused and the caller fetches again.
//!
//! Lock order: `inner`, then an entry's lock. Nothing holding an entry's write lock takes
//! `inner`; the delete log's lock is a leaf.

use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, RwLock, RwLockReadGuard};

use ot_engine_core::metrics::EngineMetrics;
use tokio::sync::watch;
use uuid::Uuid;

use super::index::VoiceprintIndex;
use crate::protocol::VoiceprintState;

/// What the store may hold.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StoreLimits {
    /// Bytes of index memory.
    pub cap_bytes: usize,
    /// Indexes held at once.
    pub max_indexes: usize,
    /// Deletions the log remembers.
    pub delete_log: usize,
}

impl Default for StoreLimits {
    fn default() -> Self {
        Self {
            cap_bytes: 512 << 20,
            max_indexes: 256,
            delete_log: 8192,
        }
    }
}

/// Why an index could not be stored.
#[derive(Debug, Clone, Copy, PartialEq, Eq, thiserror::Error)]
pub enum StoreError {
    /// Every index in the way has an open session.
    #[error("no room for the index: every index held is in use")]
    NoRoom,
    /// More deletions happened during the fetch than the log remembers; fetch again.
    #[error("too many deletions during the fetch; it must be repeated")]
    DeletesLost,
}

/// What a session sees of an index changing.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct IndexStatus {
    /// `Ready`, `Paused` (matching stops until it is re-validated) or `Off` (dropped).
    pub state: VoiceprintState,
    /// Rises with every change of the state or the rows.
    pub epoch: u64,
    /// Profiles held.
    pub profiles: u32,
}

/// One scope's index and its status channel.
#[derive(Debug)]
pub struct IndexEntry {
    index: RwLock<VoiceprintIndex>,
    status: watch::Sender<IndexStatus>,
}

impl IndexEntry {
    fn new(index: VoiceprintIndex) -> Arc<Self> {
        let profiles = u32::try_from(index.len()).unwrap_or(u32::MAX);
        let (status, _) = watch::channel(IndexStatus {
            state: VoiceprintState::Ready,
            epoch: 0,
            profiles,
        });
        Arc::new(Self {
            index: RwLock::new(index),
            status,
        })
    }

    /// The index, for reading. Readers (lookups) share it; a change waits for them.
    pub fn read(&self) -> RwLockReadGuard<'_, VoiceprintIndex> {
        self.index.read().unwrap_or_else(PoisonError::into_inner)
    }

    /// The current status.
    #[must_use]
    pub fn status(&self) -> IndexStatus {
        *self.status.borrow()
    }

    /// A receiver that wakes on every status change.
    #[must_use]
    pub(crate) fn subscribe(&self) -> watch::Receiver<IndexStatus> {
        self.status.subscribe()
    }

    /// Changes the rows; `change` says whether it did anything, and only then is the status
    /// bumped (after the change, still under the write lock).
    pub(super) fn mutate(&self, change: impl FnOnce(&mut VoiceprintIndex) -> bool) -> bool {
        let mut index = self.index.write().unwrap_or_else(PoisonError::into_inner);
        let changed = change(&mut index);
        if changed {
            let profiles = u32::try_from(index.len()).unwrap_or(u32::MAX);
            self.status.send_modify(|s| {
                s.epoch += 1;
                s.profiles = profiles;
            });
        }
        changed
    }

    /// Sets the state when it differs.
    pub(super) fn set_state(&self, state: VoiceprintState) {
        self.status.send_if_modified(|s| {
            let differs = s.state != state;
            if differs {
                s.state = state;
                s.epoch += 1;
            }
            differs
        });
    }

    /// Swaps the whole index (a reload) and resumes matching.
    fn replace(&self, index: VoiceprintIndex) {
        let mut held = self.index.write().unwrap_or_else(PoisonError::into_inner);
        let profiles = u32::try_from(index.len()).unwrap_or(u32::MAX);
        *held = index;
        self.status.send_modify(|s| {
            s.state = VoiceprintState::Ready;
            s.epoch += 1;
            s.profiles = profiles;
        });
    }
}

/// The owner part of a `scope_key` (`<owner>:<org>`).
#[must_use]
pub(crate) fn owner_of(scope_key: &str) -> &str {
    scope_key.split_once(':').map_or(scope_key, |(o, _)| o)
}

/// The organisation part of a `scope_key`; `None` for a personal scope (`-`).
#[must_use]
pub(crate) fn org_of(scope_key: &str) -> Option<&str> {
    scope_key
        .split_once(':')
        .map(|(_, o)| o)
        .filter(|o| *o != "-")
}

#[derive(Debug)]
struct DeleteLog {
    seq: u64,
    /// Highest sequence number the log has forgotten.
    forgotten_through: u64,
    entries: VecDeque<(u64, Uuid)>,
    cap: usize,
}

impl DeleteLog {
    fn append(&mut self, profile: Uuid) {
        self.seq += 1;
        self.entries.push_back((self.seq, profile));
        while self.entries.len() > self.cap {
            if let Some((seq, _)) = self.entries.pop_front() {
                self.forgotten_through = seq;
            }
        }
    }

    fn since(&self, seq: u64) -> Option<Vec<Uuid>> {
        (self.forgotten_through <= seq).then(|| {
            self.entries
                .iter()
                .filter(|(s, _)| *s > seq)
                .map(|(_, u)| *u)
                .collect()
        })
    }
}

#[derive(Debug)]
struct Slot {
    entry: Arc<IndexEntry>,
    last_used: u64,
    /// The live token of each open session using this index.
    tokens: HashMap<u64, Arc<str>>,
}

#[derive(Debug, Default)]
struct Inner {
    slots: HashMap<String, Slot>,
    clock: u64,
    next_lease: u64,
}

/// An index with a token for one of its sessions, as `entries` lists them.
#[derive(Debug, Clone)]
pub struct Held {
    /// The scope.
    pub scope_key: String,
    /// The index.
    pub entry: Arc<IndexEntry>,
    /// The token of one session using it; `None` when no session does.
    pub token: Option<Arc<str>>,
}

/// The indexes of this engine.
#[derive(Debug)]
pub struct IndexStore {
    limits: StoreLimits,
    inner: Mutex<Inner>,
    deletes: Mutex<DeleteLog>,
    metrics: Arc<EngineMetrics>,
}

/// A session's hold on an index: while it lives the index is not evicted, and its token may be
/// used for calls about the scope.
#[derive(Debug)]
pub struct Lease {
    store: Arc<IndexStore>,
    key: String,
    id: u64,
}

impl Drop for Lease {
    fn drop(&mut self) {
        let mut inner = self.store.lock();
        if let Some(slot) = inner.slots.get_mut(&self.key) {
            slot.tokens.remove(&self.id);
        }
    }
}

impl IndexStore {
    /// An empty store.
    #[must_use]
    pub fn new(limits: StoreLimits, metrics: Arc<EngineMetrics>) -> Arc<Self> {
        Arc::new(Self {
            limits,
            inner: Mutex::new(Inner::default()),
            deletes: Mutex::new(DeleteLog {
                seq: 0,
                forgotten_through: 0,
                entries: VecDeque::new(),
                cap: limits.delete_log,
            }),
            metrics,
        })
    }

    fn lock(&self) -> MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn log(&self) -> MutexGuard<'_, DeleteLog> {
        self.deletes.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The sequence number of the latest deletion; note it before fetching rows.
    #[must_use]
    pub fn delete_seq(&self) -> u64 {
        self.log().seq
    }

    /// The profiles deleted after `seq`; `None` when the log no longer reaches back that far.
    #[must_use]
    pub fn deleted_since(&self, seq: u64) -> Option<Vec<Uuid>> {
        self.log().since(seq)
    }

    /// The index of the scope whose owner is `owner`, if one is held.
    #[must_use]
    pub fn find_for_owner(&self, owner: &str) -> Option<(String, Arc<IndexEntry>)> {
        let mut inner = self.lock();
        inner.clock += 1;
        let clock = inner.clock;
        inner
            .slots
            .iter_mut()
            .find(|(key, _)| owner_of(key) == owner)
            .map(|(key, slot)| {
                slot.last_used = clock;
                (key.clone(), Arc::clone(&slot.entry))
            })
    }

    /// Every index held, each with the token of one of its sessions.
    #[must_use]
    pub fn entries(&self) -> Vec<Held> {
        self.lock()
            .slots
            .iter()
            .map(|(key, slot)| Held {
                scope_key: key.clone(),
                entry: Arc::clone(&slot.entry),
                token: slot.tokens.values().next().cloned(),
            })
            .collect()
    }

    /// The tokens of the sessions using `key`'s index, at most `limit`.
    #[must_use]
    pub(crate) fn tokens_of(&self, key: &str, limit: usize) -> Vec<Arc<str>> {
        self.lock().slots.get(key).map_or_else(Vec::new, |slot| {
            slot.tokens.values().take(limit).cloned().collect()
        })
    }

    /// Takes a hold on the index of `key` for a session with `token`.
    #[must_use]
    pub(crate) fn lease(self: &Arc<Self>, key: &str, token: &str) -> Option<Lease> {
        let mut inner = self.lock();
        inner.clock += 1;
        inner.next_lease += 1;
        let (clock, id) = (inner.clock, inner.next_lease);
        let slot = inner.slots.get_mut(key)?;
        slot.last_used = clock;
        slot.tokens.insert(id, Arc::from(token));
        Some(Lease {
            store: Arc::clone(self),
            key: key.to_owned(),
            id,
        })
    }

    /// Stores a freshly loaded index and takes a hold on it for a session with `token`. When
    /// the scope is already held its rows are replaced. `seq` is [`Self::delete_seq`] from
    /// before the rows were fetched.
    ///
    /// # Errors
    ///
    /// [`StoreError::NoRoom`], [`StoreError::DeletesLost`].
    pub fn publish(
        self: &Arc<Self>,
        index: VoiceprintIndex,
        seq: u64,
        token: &str,
    ) -> Result<(Arc<IndexEntry>, Lease), StoreError> {
        let key = index.scope_key().to_owned();
        let entry = self.install(index, seq)?;
        let lease = self.lease(&key, token).ok_or(StoreError::NoRoom)?;
        Ok((entry, lease))
    }

    /// Replaces the rows of an index already held (a reload); a scope no longer held is not
    /// stored again, because nobody uses it.
    ///
    /// # Errors
    ///
    /// [`StoreError::DeletesLost`].
    pub(crate) fn reload(
        self: &Arc<Self>,
        index: VoiceprintIndex,
        seq: u64,
    ) -> Result<(), StoreError> {
        if self.lock().slots.contains_key(index.scope_key()) {
            self.install(index, seq).map(drop)
        } else {
            Ok(())
        }
    }

    fn install(
        self: &Arc<Self>,
        mut index: VoiceprintIndex,
        seq: u64,
    ) -> Result<Arc<IndexEntry>, StoreError> {
        let mut inner = self.lock();
        for gone in self.deleted_since(seq).ok_or(StoreError::DeletesLost)? {
            index.remove(&gone);
        }
        inner.clock += 1;
        let clock = inner.clock;
        let key = index.scope_key().to_owned();
        let entry = if let Some(slot) = inner.slots.get_mut(&key) {
            slot.last_used = clock;
            slot.entry.replace(index);
            Arc::clone(&slot.entry)
        } else {
            self.make_room(&mut inner, index.bytes())?;
            let entry = IndexEntry::new(index);
            inner.slots.insert(
                key,
                Slot {
                    entry: Arc::clone(&entry),
                    last_used: clock,
                    tokens: HashMap::new(),
                },
            );
            entry
        };
        self.refresh_gauges(&inner);
        Ok(entry)
    }

    /// Evicts least recently used indexes without a session until `need` more bytes and one
    /// more index fit.
    fn make_room(&self, inner: &mut Inner, need: usize) -> Result<(), StoreError> {
        loop {
            let held: usize = inner.slots.values().map(|s| s.entry.read().bytes()).sum();
            if held + need <= self.limits.cap_bytes && inner.slots.len() < self.limits.max_indexes {
                return Ok(());
            }
            let victim = inner
                .slots
                .iter()
                .filter(|(_, s)| s.tokens.is_empty())
                .min_by_key(|(_, s)| s.last_used)
                .map(|(k, _)| k.clone())
                .ok_or(StoreError::NoRoom)?;
            if let Some(slot) = inner.slots.remove(&victim) {
                slot.entry.set_state(VoiceprintState::Off);
            }
        }
    }

    /// A profile was deleted: logs it, then removes it from every index. From the instant this
    /// returns no lookup can return it.
    pub fn apply_delete(&self, profile: &Uuid) {
        self.log().append(*profile);
        let entries: Vec<Arc<IndexEntry>> = self
            .lock()
            .slots
            .values()
            .map(|s| Arc::clone(&s.entry))
            .collect();
        for entry in entries {
            entry.mutate(|index| index.remove(profile));
        }
        self.refresh_gauges(&self.lock());
    }

    /// Stops matching on every index until it is validated again (the subscription to the
    /// change channel was lost, so events may have been missed).
    pub fn mark_unverified(&self) {
        for held in self.entries() {
            if held.entry.status().state == VoiceprintState::Ready {
                held.entry.set_state(VoiceprintState::Paused);
            }
        }
    }

    /// Removes an index: its sessions are told it is gone.
    pub(crate) fn drop_index(&self, key: &str) {
        let mut inner = self.lock();
        if let Some(slot) = inner.slots.remove(key) {
            slot.entry.set_state(VoiceprintState::Off);
        }
        self.refresh_gauges(&inner);
    }

    /// Refreshes the gauges after rows were applied outside the store.
    pub(crate) fn refresh(&self) {
        self.refresh_gauges(&self.lock());
    }

    fn refresh_gauges(&self, inner: &Inner) {
        let (mut bytes, mut profiles) = (0_usize, 0_usize);
        for slot in inner.slots.values() {
            let index = slot.entry.read();
            bytes += index.bytes();
            profiles += index.len();
        }
        let live = &self.metrics.live;
        live.voiceprint_index_bytes
            .set(i64::try_from(bytes).unwrap_or(i64::MAX));
        live.voiceprint_profiles
            .set(i64::try_from(profiles).unwrap_or(i64::MAX));
    }
}
