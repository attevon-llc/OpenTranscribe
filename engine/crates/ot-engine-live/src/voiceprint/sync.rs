//! Keeping the indexes true to Python: the load at session start, the `voiceprint_changes`
//! channel, and re-validation.
//!
//! - **Session start.** An owner scope already held is re-validated with a one-profile
//!   `GetProfileCentroids` (its first chunk carries the scope version and the bands, a superset
//!   of what `ValidateIndexVersion` answers) and shared when the version is equal; otherwise,
//!   and for a scope not held, the whole scope is streamed into a new index and stored.
//!   Two sessions of one owner starting together load once (a lock per owner).
//! - **Events** (plan §3.6, contract in `backend/app/internal_rpc/CLAUDE.md`): `delete` removes
//!   the profile from every index with no call at all; `upsert` fetches that one profile with
//!   the token of a session using the index (`not_visible` removes it); `scope_changed`
//!   re-validates every index. Pub/sub is at most once, so
//! - **every index with an open session is re-validated every `revalidate` (60 s)**, with
//!   `ValidateIndexVersion`: not current reloads it (matching is paused meanwhile), "voiceprints
//!   no longer allowed" drops it. An index with no session is validated at the next session
//!   start, so it needs no token here.
//! - **A lost subscription pauses matching on every index** until the re-subscribed channel and
//!   a validation say it is true again.
//!
//! A one-profile upsert does not make the index's scope version equal to Python's (other
//! changes may have happened that no event reported), so the next validation reloads an index
//! that took an upsert. That is the price of never claiming a version the rows do not have.
//!
//! Every call is bounded by a deadline and retried a bounded number of times through
//! [`with_retry`]; the event queue is bounded and, when full, falls back to a full validation.
//!
//! Docs: <https://docs.rs/redis/1.8.4/redis/aio/struct.PubSub.html> (`subscribe`,
//! `into_on_message`), <https://redis.io/docs/latest/develop/pubsub/> (at-most-once delivery),
//! <https://docs.rs/tokio/1.54.1/tokio/sync/struct.Mutex.html> (an async lock held across
//! `.await`).

use std::collections::HashMap;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use futures_util::StreamExt;
use ot_engine_core::metrics::EngineMetrics;
use serde::Deserialize;
use tokio::sync::{Notify, OwnedMutexGuard, mpsc};
use tokio_util::sync::CancellationToken;
use uuid::Uuid;

use super::VoiceprintSettings;
use super::index::{IndexError, VoiceprintIndex, check_model};
use super::source::{ChunkStream, ProfileChunk, ProfileControl, ProfileError};
use super::store::{Held, IndexEntry, IndexStore, Lease, StoreError, org_of, owner_of};
use crate::control::{Retryable, with_retry};
use crate::protocol::VoiceprintState;

/// The Redis channel Python publishes on.
pub const CHANNEL: &str = "voiceprint_changes";
/// Events waiting for the slow path (`upsert`, `scope_changed`).
const QUEUE: usize = 1024;
/// Tokens tried for one validation when the first is refused.
const TOKEN_TRIES: usize = 3;

/// Why an index could not be loaded or synced.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum SyncError {
    /// The API said no, or could not answer.
    #[error(transparent)]
    Profile(#[from] ProfileError),
    /// The rows are not usable (another embedding space, too many profiles).
    #[error(transparent)]
    Index(#[from] IndexError),
    /// The store cannot hold the index.
    #[error(transparent)]
    Store(#[from] StoreError),
}

impl Retryable for SyncError {
    fn timed_out() -> Self {
        Self::Profile(ProfileError::timed_out())
    }

    fn retryable(&self) -> bool {
        match self {
            Self::Profile(e) => e.retryable(),
            Self::Store(e) => *e == StoreError::DeletesLost,
            Self::Index(_) => false,
        }
    }
}

fn unavailable(why: &str) -> SyncError {
    SyncError::Profile(ProfileError::Unavailable(why.to_owned()))
}

/// What a session gets from [`IndexSync::attach`].
#[derive(Debug)]
pub struct Attached {
    /// The index.
    pub entry: Arc<IndexEntry>,
    /// Keeps the index from being evicted; drop it when the session ends.
    pub lease: Lease,
}

/// A `voiceprint_changes` event.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Change {
    /// A profile's voiceprint was written.
    Upsert {
        /// The profile.
        profile: Uuid,
        /// HMAC of the owner; `None` with `org` `None` means everyone.
        owner: Option<String>,
        /// HMAC of the organisation.
        org: Option<String>,
    },
    /// A profile's voiceprint was deleted.
    Delete {
        /// The profile.
        profile: Uuid,
    },
    /// Who may match whom changed.
    ScopeChanged {
        /// HMAC of the user whose scope changed.
        owner: Option<String>,
        /// HMAC of the organisation whose scope changed.
        org: Option<String>,
    },
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Op {
    Upsert,
    Delete,
    ScopeChanged,
}

#[derive(Debug, Deserialize)]
struct Wire {
    v: u32,
    op: Op,
    #[serde(default)]
    profile_uuid: Option<String>,
    #[serde(default)]
    owner: Option<String>,
    #[serde(default)]
    org: Option<String>,
    #[serde(default)]
    published_unix_us: Option<u64>,
}

/// Parses one message of [`CHANNEL`]: the change and when Python published it (Unix µs). A
/// message of another version, or one that is not an event, is `None`.
#[must_use]
pub fn parse_change(payload: &[u8]) -> Option<(Change, Option<u64>)> {
    let wire: Wire = serde_json::from_slice(payload)
        .ok()
        .filter(|w: &Wire| w.v == 1)?;
    let profile = wire
        .profile_uuid
        .as_deref()
        .and_then(|p| Uuid::parse_str(p).ok());
    let change = match (wire.op, profile) {
        (Op::Upsert, Some(profile)) => Change::Upsert {
            profile,
            owner: wire.owner,
            org: wire.org,
        },
        (Op::Delete, Some(profile)) => Change::Delete { profile },
        (Op::ScopeChanged, _) => Change::ScopeChanged {
            owner: wire.owner,
            org: wire.org,
        },
        _ => return None,
    };
    Some((change, wire.published_unix_us))
}

/// Whether an event naming `owner` and `org` can affect the index of `scope_key`. An event that
/// names nobody affects everyone.
fn concerns(scope_key: &str, owner: Option<&str>, org: Option<&str>) -> bool {
    (owner.is_none() && org.is_none())
        || owner == Some(owner_of(scope_key))
        || (org.is_some() && org == org_of(scope_key))
}

fn unix_us() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| u64::try_from(d.as_micros()).unwrap_or(u64::MAX))
}

/// Loads, shares and syncs the indexes of one store.
pub struct IndexSync {
    store: Arc<IndexStore>,
    control: Arc<dyn ProfileControl>,
    settings: VoiceprintSettings,
    metrics: Arc<EngineMetrics>,
    owners: Mutex<HashMap<String, Arc<tokio::sync::Mutex<()>>>>,
    wake: Notify,
}

impl std::fmt::Debug for IndexSync {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("IndexSync").finish_non_exhaustive()
    }
}

impl IndexSync {
    /// A syncer over `store`, calling the API through `control`.
    #[must_use]
    pub fn new(
        store: Arc<IndexStore>,
        control: Arc<dyn ProfileControl>,
        settings: VoiceprintSettings,
        metrics: Arc<EngineMetrics>,
    ) -> Arc<Self> {
        Arc::new(Self {
            store,
            control,
            settings,
            metrics,
            owners: Mutex::new(HashMap::new()),
            wake: Notify::new(),
        })
    }

    /// The store.
    #[must_use]
    pub const fn store(&self) -> &Arc<IndexStore> {
        &self.store
    }

    // ---- session start ------------------------------------------------------------------

    /// Gives a session the index of its owner scope: the one held when Python says it is still
    /// current, else a fresh load.
    ///
    /// # Errors
    ///
    /// [`SyncError`]: `Profile(NotAllowed)` when voiceprints are not allowed for the session,
    /// `Profile(Unavailable)` after the retries, `Index(ModelMismatch)` for rows of another
    /// embedding space, `Store(NoRoom)` when no index can be evicted to make room.
    pub async fn attach(&self, owner: &str, token: &str) -> Result<Attached, SyncError> {
        let _one_load = self.owner_lock(owner).await;
        if let Some((key, entry)) = self.store.find_for_owner(owner)
            && let Some(lease) = self.share(&key, &entry, token).await?
        {
            return Ok(Attached { entry, lease });
        }
        let (entry, lease) = with_retry(self.settings.load, || async {
            let (index, seq) = self.load_scope(token).await?;
            Ok::<_, SyncError>(self.store.publish(index, seq, token)?)
        })
        .await?;
        Ok(Attached { entry, lease })
    }

    async fn owner_lock(&self, owner: &str) -> OwnedMutexGuard<()> {
        let lock = {
            let mut owners = self.owners.lock().unwrap_or_else(PoisonError::into_inner);
            owners.retain(|_, l| Arc::strong_count(l) > 1);
            Arc::clone(owners.entry(owner.to_owned()).or_default())
        };
        lock.lock_owned().await
    }

    /// Re-validates a held index for a starting session; `None` when it must be loaded again.
    async fn share(
        &self,
        key: &str,
        entry: &Arc<IndexEntry>,
        token: &str,
    ) -> Result<Option<Lease>, SyncError> {
        let Some(probe) = entry.read().any_profile() else {
            return Ok(None);
        };
        let only = [probe];
        let chunks = with_retry(self.settings.call, || self.fetch(token, &only)).await?;
        let Some(first) = chunks.first() else {
            return Ok(None);
        };
        check_model(&self.settings.model, first)?;
        let same = {
            let index = entry.read();
            first.scope_key == index.scope_key() && first.scope_version == index.scope_version()
        };
        if !same {
            return Ok(None);
        }
        if let Some(bands) = first.bands {
            entry.mutate(|index| {
                index.set_bands(bands);
                false
            });
        }
        for chunk in &chunks {
            entry.mutate(|index| {
                chunk
                    .not_visible
                    .iter()
                    .fold(false, |c, u| index.remove(u) | c)
            });
        }
        entry.set_state(VoiceprintState::Ready);
        Ok(self.store.lease(key, token))
    }

    // ---- calls ----------------------------------------------------------------------------

    async fn next_chunk(
        &self,
        stream: &mut ChunkStream,
    ) -> Result<Option<ProfileChunk>, SyncError> {
        match tokio::time::timeout(self.settings.chunk_timeout, stream.next()).await {
            Ok(Some(chunk)) => Ok(Some(chunk?)),
            Ok(None) => Ok(None),
            Err(_) => Err(unavailable("no chunk in time")),
        }
    }

    /// The chunks answering a request for `only`, to the last.
    async fn fetch(&self, token: &str, only: &[Uuid]) -> Result<Vec<ProfileChunk>, SyncError> {
        let mut stream = self.control.profile_centroids(token, only).await?;
        let mut chunks = Vec::new();
        while let Some(chunk) = self.next_chunk(&mut stream).await? {
            let last = chunk.last;
            chunks.push(chunk);
            if last {
                return Ok(chunks);
            }
            if chunks.len() > only.len() + 2 {
                return Err(unavailable("more chunks than profiles asked for"));
            }
        }
        Err(unavailable("the stream ended before its last chunk"))
    }

    /// Streams the whole scope into a new index. Returns it with the delete sequence number from
    /// before the first row was asked for.
    async fn load_scope(&self, token: &str) -> Result<(VoiceprintIndex, u64), SyncError> {
        let seq = self.store.delete_seq();
        let mut stream = self.control.profile_centroids(token, &[]).await?;
        let mut index: Option<VoiceprintIndex> = None;
        let mut complete = false;
        while let Some(chunk) = self.next_chunk(&mut stream).await? {
            check_model(&self.settings.model, &chunk)?;
            let into = if let Some(index) = index.as_mut() {
                if index.scope_key() != chunk.scope_key
                    || index.scope_version() != chunk.scope_version
                {
                    return Err(unavailable("the scope changed during the load"));
                }
                index
            } else {
                let bands = chunk
                    .bands
                    .ok_or_else(|| unavailable("the first chunk has no bands"))?;
                index.insert(
                    VoiceprintIndex::new(
                        chunk.scope_key.clone(),
                        chunk.scope_version.clone(),
                        bands,
                        self.settings.max_profiles,
                    )
                    .placed(self.settings.device.clone()),
                )
            };
            into.upsert_all(&chunk.rows)?;
            for gone in &chunk.not_visible {
                into.remove(gone);
            }
            if chunk.last {
                complete = true;
                break;
            }
        }
        index
            .filter(|_| complete)
            .map(|index| (index, seq))
            .ok_or_else(|| unavailable("the stream ended before its last chunk"))
    }

    // ---- events ---------------------------------------------------------------------------

    /// Applies a `delete` now. Synchronous: it is the one change that must not wait.
    pub fn apply_delete(&self, profile: &Uuid, published_unix_us: Option<u64>) {
        self.store.apply_delete(profile);
        self.observe_lag(published_unix_us);
    }

    fn observe_lag(&self, published_unix_us: Option<u64>) {
        if let Some(p) = published_unix_us {
            let lag = unix_us().saturating_sub(p);
            self.metrics
                .live
                .voiceprint_sync_seconds
                .observe(Duration::from_micros(lag).as_secs_f64());
        }
    }

    /// Applies an `upsert` or `scope_changed` (the slow path: a call to Python).
    pub async fn apply_slow(&self, change: &Change, published_unix_us: Option<u64>) {
        match change {
            Change::Upsert {
                profile,
                owner,
                org,
            } => {
                for held in self.affected(owner.as_deref(), org.as_deref()) {
                    self.fetch_upsert(&held, profile).await;
                }
                self.observe_lag(published_unix_us);
            }
            Change::ScopeChanged { owner, org } => {
                for held in self.affected(owner.as_deref(), org.as_deref()) {
                    self.revalidate(&held).await;
                }
                self.observe_lag(published_unix_us);
            }
            Change::Delete { profile } => self.apply_delete(profile, published_unix_us),
        }
    }

    /// The indexes with an open session that an event naming `owner` and `org` can affect.
    fn affected(&self, owner: Option<&str>, org: Option<&str>) -> Vec<Held> {
        self.store
            .entries()
            .into_iter()
            .filter(|h| h.token.is_some() && concerns(&h.scope_key, owner, org))
            .collect()
    }

    async fn fetch_upsert(&self, held: &Held, profile: &Uuid) {
        let Some(token) = held.token.as_deref() else {
            return;
        };
        let seq = self.store.delete_seq();
        let only = [*profile];
        let chunks = match with_retry(self.settings.call, || self.fetch(token, &only)).await {
            Ok(c) => c,
            Err(e) => {
                tracing::warn!(error = %e, "voiceprint upsert not fetched; the next validation repairs it");
                return;
            }
        };
        let mut log_lost = false;
        for chunk in chunks.iter().filter(|c| c.scope_key == held.scope_key) {
            if let Err(e) = check_model(&self.settings.model, chunk) {
                tracing::error!(error = %e, "voiceprint upsert in another embedding space ignored");
                continue;
            }
            held.entry.mutate(|index| {
                let Some(deleted) = self.store.deleted_since(seq) else {
                    log_lost = true;
                    return false;
                };
                let mut changed = false;
                for gone in &chunk.not_visible {
                    changed |= index.remove(gone);
                }
                for row in chunk.rows.iter().filter(|r| !deleted.contains(&r.uuid)) {
                    if index.version_of(&row.uuid) == Some(row.version) {
                        continue;
                    }
                    match index.upsert(row) {
                        Ok(()) => changed = true,
                        Err(e) => tracing::warn!(profile = %row.uuid, error = %e, "voiceprint row not applied"),
                    }
                }
                changed
            });
        }
        self.store.refresh();
        if log_lost {
            self.revalidate(held).await;
        }
    }

    // ---- validation -------------------------------------------------------------------------

    /// Re-validates every index with an open session.
    pub async fn revalidate_all(&self) {
        for held in self
            .store
            .entries()
            .into_iter()
            .filter(|h| h.token.is_some())
        {
            self.revalidate(&held).await;
        }
    }

    async fn revalidate(&self, held: &Held) {
        for token in self.store.tokens_of(&held.scope_key, TOKEN_TRIES) {
            let version = held.entry.read().scope_version().to_vec();
            let answer = with_retry(self.settings.call, || {
                self.control.validate_index(&token, &version)
            })
            .await;
            match answer {
                Ok(v) if !v.voiceprints_allowed => {
                    self.store.drop_index(&held.scope_key);
                    return;
                }
                Ok(v) if v.current => {
                    held.entry.set_state(VoiceprintState::Ready);
                    return;
                }
                Ok(_) => return self.reload(held, &token).await,
                Err(ProfileError::Refused(_)) => {}
                Err(ProfileError::NotAllowed) => {
                    self.store.drop_index(&held.scope_key);
                    return;
                }
                Err(e) => {
                    tracing::warn!(error = %e, scope = %held.scope_key, "voiceprint index not validated");
                    return;
                }
            }
        }
    }

    /// Reloads a stale index; matching is paused until the new rows are in.
    async fn reload(&self, held: &Held, token: &str) {
        held.entry.set_state(VoiceprintState::Paused);
        let loaded = with_retry(self.settings.load, || async {
            let (index, seq) = self.load_scope(token).await?;
            Ok::<_, SyncError>(self.store.reload(index, seq)?)
        })
        .await;
        match loaded {
            Ok(()) => {}
            Err(SyncError::Profile(ProfileError::NotAllowed)) => {
                self.store.drop_index(&held.scope_key);
            }
            Err(e) => {
                tracing::warn!(error = %e, scope = %held.scope_key, "voiceprint index not reloaded; matching stays paused");
            }
        }
    }

    // ---- the Redis side ---------------------------------------------------------------------

    /// Runs until `shutdown`: subscribes to [`CHANNEL`] (reconnecting with a capped backoff, 1 s
    /// doubling to 30 s), applies every event, and re-validates every `revalidate`.
    ///
    /// A lost subscription pauses matching on every index; each (re)subscription is followed by
    /// a validation of every index.
    pub async fn run(self: Arc<Self>, client: redis::Client, shutdown: CancellationToken) {
        let (slow_tx, slow_rx) = mpsc::channel(QUEUE);
        let worker = Arc::clone(&self).work(slow_rx);
        let reader = self.read(client, slow_tx);
        tokio::select! {
            () = shutdown.cancelled() => {}
            () = worker => {}
            () = reader => {}
        }
    }

    async fn work(self: Arc<Self>, mut slow: mpsc::Receiver<(Change, Option<u64>)>) {
        let mut tick = tokio::time::interval(self.settings.revalidate);
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        loop {
            tokio::select! {
                next = slow.recv() => match next {
                    Some((change, published)) => self.apply_slow(&change, published).await,
                    None => return,
                },
                () = self.wake.notified() => self.revalidate_all().await,
                _ = tick.tick() => self.revalidate_all().await,
            }
        }
    }

    async fn read(&self, client: redis::Client, slow: mpsc::Sender<(Change, Option<u64>)>) {
        let mut backoff = Duration::from_secs(1);
        loop {
            let run = async {
                let mut pubsub = client.get_async_pubsub().await?;
                pubsub.subscribe(CHANNEL).await?;
                tracing::info!(channel = CHANNEL, "voiceprint changes subscribed");
                self.wake.notify_one();
                let mut stream = pubsub.into_on_message();
                while let Some(msg) = stream.next().await {
                    self.handle(msg.get_payload_bytes(), &slow);
                }
                Ok::<(), redis::RedisError>(())
            };
            match run.await {
                Ok(()) => tracing::warn!("voiceprint change stream ended; reconnecting"),
                Err(e) => {
                    tracing::warn!(error = %e, "voiceprint change subscriber failed; reconnecting")
                }
            }
            self.store.mark_unverified();
            tokio::time::sleep(backoff).await;
            backoff = (backoff * 2).min(Duration::from_secs(30));
        }
    }

    /// One message: a delete is applied at once, anything else queued; a full queue pauses
    /// matching and asks for a full validation, which covers what was dropped.
    fn handle(&self, payload: &[u8], slow: &mpsc::Sender<(Change, Option<u64>)>) {
        let Some((change, published)) = parse_change(payload) else {
            tracing::warn!("malformed voiceprint_changes message ignored");
            return;
        };
        if let Change::Delete { profile } = &change {
            self.apply_delete(profile, published);
        } else if slow.try_send((change, published)).is_err() {
            tracing::warn!("voiceprint event queue full; validating every index");
            self.store.mark_unverified();
            self.wake.notify_one();
        }
    }
}
