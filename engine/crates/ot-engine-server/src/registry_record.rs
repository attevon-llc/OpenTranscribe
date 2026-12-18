//! This engine's record in the fleet registry: one Redis key per engine, refreshed on a
//! heartbeat and left to expire, which the API and the workers read to route across several
//! engines (`backend/app/engine_client/fleet.py`).
//!
//! * **Key and lifetime.** `engine:<engine_id>`, written with `SET key value EX ttl`
//!   (<https://redis.io/docs/latest/commands/set/>) every third of `fleet.heartbeat_ttl_s`, so a
//!   record outlives two missed refreshes and an engine that stops or loses Redis leaves the
//!   registry within the TTL with no reaper (key expiry,
//!   <https://redis.io/docs/latest/commands/expire/>). A clean stop deletes the key.
//! * **Contents (record version 2).** The address and gRPC target, the routable live name,
//!   family, profile, configuration hash, readiness, `draining`, features, loaded models,
//!   free and in-flight audio-seconds, the queue depth per class and the free live slots (in
//!   total and per kind). The
//!   capacity half is exactly `AdminService.Capacity`'s answer, built by that service, so the
//!   record and the RPC can never disagree.
//! * **Drain.** [`Advertiser::mark_draining`] publishes `draining = true` before the server's
//!   admission starts refusing (`serve.rs`), so the backend stops routing new work here while
//!   the engine still accepts what is already on its way.
//! * **Redis.** The one under `live.redis_url` (and `live.redis_password_file`): the engine has
//!   one Redis. The connection is redis-rs's `ConnectionManager` (reconnects on its own,
//!   <https://docs.rs/redis/1.8.4/redis/aio/struct.ConnectionManager.html>), and every call is
//!   bounded. A failed write is logged and retried at the next beat; it never stops the engine.

use std::collections::BTreeMap;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use ot_engine_config::FleetConfig;
use ot_engine_proto::v1 as pb;
use pb::admin_service_server::AdminService as _;
use serde::{Deserialize, Serialize};
use tokio_util::sync::CancellationToken;

use crate::grpc::admin::AdminService;
use crate::state::Shared;

/// The record layout this build writes; the backend skips a record of any other version.
pub const RECORD_VERSION: u32 = 2;
/// The registry's key prefix; the key is the prefix and the engine id.
pub const KEY_PREFIX: &str = "engine:";
/// Bound on one Redis call.
const REDIS_TIMEOUT: Duration = Duration::from_secs(2);

/// Where records are written: Redis in the engine, an in-memory store in the tests.
#[async_trait]
pub trait RecordStore: Send + Sync {
    /// Writes `value` at `key`, expiring after `ttl`.
    async fn put(&self, key: &str, value: &str, ttl: Duration) -> Result<(), String>;
    /// Deletes `key`.
    async fn remove(&self, key: &str) -> Result<(), String>;
}

/// The Redis store.
pub(crate) struct RedisRecordStore {
    client: redis::Client,
    conn: tokio::sync::OnceCell<redis::aio::ConnectionManager>,
}

/// Never prints the client: its connection info carries the Redis password.
impl std::fmt::Debug for RedisRecordStore {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RedisRecordStore")
            .field("connected", &self.conn.initialized())
            .finish_non_exhaustive()
    }
}

impl RedisRecordStore {
    /// A store over `client`; the connection opens at the first write.
    #[must_use]
    pub(crate) fn new(client: redis::Client) -> Self {
        Self {
            client,
            conn: tokio::sync::OnceCell::new(),
        }
    }

    async fn call<T: redis::FromRedisValue>(&self, cmd: redis::Cmd) -> Result<T, String> {
        let cfg = redis::aio::ConnectionManagerConfig::new()
            .set_connection_timeout(Some(REDIS_TIMEOUT))
            .set_response_timeout(Some(REDIS_TIMEOUT))
            .set_number_of_retries(1);
        let call = async {
            let mut conn = self
                .conn
                .get_or_try_init(|| {
                    redis::aio::ConnectionManager::new_with_config(self.client.clone(), cfg)
                })
                .await?
                .clone();
            cmd.query_async::<T>(&mut conn).await
        };
        tokio::time::timeout(REDIS_TIMEOUT, call)
            .await
            .map_err(|_| "timed out".to_owned())?
            .map_err(|e| e.to_string())
    }
}

#[async_trait]
impl RecordStore for RedisRecordStore {
    async fn put(&self, key: &str, value: &str, ttl: Duration) -> Result<(), String> {
        let cmd = redis::cmd("SET")
            .arg(key)
            .arg(value)
            .arg("EX")
            .arg(ttl.as_secs().max(1))
            .to_owned();
        self.call::<()>(cmd).await
    }

    async fn remove(&self, key: &str) -> Result<(), String> {
        self.call::<()>(redis::cmd("DEL").arg(key).to_owned()).await
    }
}

/// One engine's record (version [`RECORD_VERSION`]), as JSON in Redis.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Record {
    /// [`RECORD_VERSION`].
    pub version: u32,
    /// The process's id (`AdminService.Capacity`'s `engine_id`).
    pub engine_id: String,
    /// `fleet.advertise_url`: the HTTP base URL.
    pub address: String,
    /// `host:port` of the gRPC listener, on the advertised host.
    pub grpc: String,
    /// `live.engine_name`: the name a live token and the live proxy path carry.
    pub live_name: String,
    /// `fleet.family`.
    pub family: String,
    /// The resolved GPU profile.
    pub profile: String,
    /// sha256 of the effective configuration.
    pub config_sha256: String,
    /// The binary's version.
    pub engine_version: String,
    /// Ready (models verified) and not degraded: what `/readyz` answers 200 for.
    pub ready: bool,
    /// Leaving: route nothing new here.
    pub draining: bool,
    /// The features served.
    pub features: Vec<String>,
    /// Models loaded and ready.
    pub loaded_models: Vec<String>,
    /// Audio-seconds admission would still accept.
    pub free_audio_seconds: f64,
    /// Audio-seconds charged and not yet released.
    pub inflight_audio_seconds: f64,
    /// Queued jobs per admission class.
    pub queue_depth: BTreeMap<String, u32>,
    /// Free live-session slots.
    pub live_slots_free: u32,
    /// Free live-session slots of each kind (a slot of one kind never serves another).
    pub live_slots_free_by_kind: BTreeMap<String, u32>,
    /// When this record was written, ms since the Unix epoch.
    pub heartbeat_unix_ms: u64,
    /// The record's TTL, seconds.
    pub ttl_s: u64,
}

/// What an engine says about itself that does not change while it runs.
#[derive(Debug, Clone)]
pub(crate) struct Identity {
    /// `fleet.advertise_url`.
    pub address: String,
    /// `host:port` of the gRPC listener.
    pub grpc: String,
    /// `live.engine_name`.
    pub live_name: String,
    /// `fleet.family`.
    pub family: String,
    /// `fleet.heartbeat_ttl_s`.
    pub ttl: Duration,
}

impl Identity {
    /// The identity of an engine configured with `fleet`, whose gRPC listener is on `grpc_port`.
    #[must_use]
    pub(crate) fn new(fleet: &FleetConfig, live_name: &str, grpc_port: u16) -> Self {
        let address = fleet.advertise_url.trim_end_matches('/').to_owned();
        let host = address
            .split_once("://")
            .map_or(address.as_str(), |(_, rest)| rest)
            .split(['/', ':'])
            .next()
            .unwrap_or_default()
            .to_owned();
        Self {
            grpc: format!("{host}:{grpc_port}"),
            address,
            live_name: live_name.to_owned(),
            family: fleet.family.clone(),
            ttl: Duration::from_secs(fleet.heartbeat_ttl_s),
        }
    }
}

/// Writes this engine's record on a heartbeat, flips it to `draining`, and withdraws it.
pub(crate) struct Advertiser {
    store: Arc<dyn RecordStore>,
    shared: Arc<Shared>,
    identity: Identity,
    key: String,
    draining: AtomicBool,
}

impl std::fmt::Debug for Advertiser {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Advertiser")
            .field("key", &self.key)
            .field("draining", &self.draining)
            .finish_non_exhaustive()
    }
}

impl Advertiser {
    /// An advertiser of the engine whose state is `shared`.
    #[must_use]
    pub(crate) fn new(
        store: Arc<dyn RecordStore>,
        shared: Arc<Shared>,
        identity: Identity,
    ) -> Self {
        let key = format!("{KEY_PREFIX}{}", shared.info.engine_id);
        Self {
            store,
            shared,
            identity,
            key,
            draining: AtomicBool::new(false),
        }
    }

    /// How often the record is refreshed: a third of its TTL.
    #[must_use]
    pub(crate) fn period(&self) -> Duration {
        self.identity.ttl / 3
    }

    /// The record as of now.
    pub(crate) async fn record(&self) -> Record {
        let s = &self.shared;
        let capacity = AdminService::new(Arc::clone(s))
            .capacity(tonic::Request::new(pb::CapacityRequest {}))
            .await
            .map(tonic::Response::into_inner)
            .unwrap_or_default();
        let id = &self.identity;
        Record {
            version: RECORD_VERSION,
            engine_id: s.info.engine_id.clone(),
            address: id.address.clone(),
            grpc: id.grpc.clone(),
            live_name: id.live_name.clone(),
            family: id.family.clone(),
            profile: s.info.profile.clone(),
            config_sha256: s.info.config_sha256.clone(),
            engine_version: s.info.engine_version.to_owned(),
            ready: s.readiness.is_ready() && crate::http::degraded(&s.metrics).is_none(),
            draining: self.draining.load(Ordering::SeqCst),
            features: capacity.features,
            loaded_models: capacity.loaded_models,
            free_audio_seconds: capacity.free_audio_seconds,
            inflight_audio_seconds: s.admission.snapshot().inflight_audio_s,
            queue_depth: capacity.queue_depth.into_iter().collect(),
            live_slots_free: capacity.live_slots_free,
            live_slots_free_by_kind: capacity.live_slots_free_by_kind.into_iter().collect(),
            heartbeat_unix_ms: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_or(0, |d| u64::try_from(d.as_millis()).unwrap_or(u64::MAX)),
            ttl_s: id.ttl.as_secs(),
        }
    }

    /// Writes the record now; `false` (logged) when the store refused it.
    pub(crate) async fn publish(&self) -> bool {
        let record = self.record().await;
        let body = match serde_json::to_string(&record) {
            Ok(b) => b,
            Err(e) => {
                tracing::warn!(error = %e, "fleet record cannot be encoded");
                return false;
            }
        };
        match self.store.put(&self.key, &body, self.identity.ttl).await {
            Ok(()) => true,
            Err(e) => {
                tracing::warn!(key = %self.key, error = %e, "fleet record not written; retried at the next beat");
                false
            }
        }
    }

    /// Refreshes the record every [`Advertiser::period`] until `stop`.
    pub(crate) async fn run(self: Arc<Self>, stop: CancellationToken) {
        let mut beat = tokio::time::interval(self.period());
        beat.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        loop {
            tokio::select! {
                () = stop.cancelled() => return,
                _ = beat.tick() => {
                    self.publish().await;
                }
            }
        }
    }

    /// Marks the record `draining` and writes it at once.
    pub(crate) async fn mark_draining(&self) {
        self.draining.store(true, Ordering::SeqCst);
        if self.publish().await {
            tracing::info!(key = %self.key, "fleet record marked draining");
        }
    }

    /// Deletes the record (a clean stop); the TTL covers every other way out.
    pub(crate) async fn withdraw(&self) {
        if let Err(e) = self.store.remove(&self.key).await {
            tracing::warn!(key = %self.key, error = %e, "fleet record not deleted; it expires on its TTL");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fleet(url: &str) -> FleetConfig {
        FleetConfig {
            advertise_url: url.to_owned(),
            family: "cuda-rtx30".to_owned(),
            heartbeat_ttl_s: 15,
        }
    }

    #[test]
    fn the_grpc_target_is_the_advertised_host_on_the_grpc_port() {
        let id = Identity::new(&fleet("http://ot-engine-b:8710/"), "ot-engine-b", 8711);
        assert_eq!(id.address, "http://ot-engine-b:8710");
        assert_eq!(id.grpc, "ot-engine-b:8711");
        assert_eq!(id.ttl, Duration::from_secs(15));
        let id = Identity::new(&fleet("https://engine.example/base"), "ot-engine", 9000);
        assert_eq!(id.grpc, "engine.example:9000");
    }
}
