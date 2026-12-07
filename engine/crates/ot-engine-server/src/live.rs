//! Live sessions on this engine (Wave 4 plan §4.3): the `/v1/live` route, the parts sessions
//! are built from, the `LiveControl` client, and the background work (revocations, key reload,
//! idle-slot sweep).
//!
//! The route is mounted only when `[live]` configures a slot. A key directory that cannot be
//! read leaves live off with an error in the log; batch serving is unaffected. The route is not
//! behind the internal secret: the browser reaches it through the same-origin proxy and is
//! authenticated by its live token.
//!
//! Docs: <https://docs.rs/tonic/0.14.9/tonic/transport/struct.Endpoint.html> (`connect_lazy`,
//! `connect_timeout`, `timeout`), <https://docs.rs/redis/1.8.4/redis/struct.Client.html>,
//! <https://docs.rs/tokio/1.54.1/tokio/signal/unix/fn.signal.html> (SIGHUP).

use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant};

use async_trait::async_trait;
use ot_engine_config::LiveConfig;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::auth::{KeySet, RedisJtiStore};
use ot_engine_live::control::{ControlError, LiveControl};
use ot_engine_live::parts::LiveParts;
use ot_engine_live::protocol::LiveEngineKind;
use ot_engine_live::revoke::{self, Revocations};
use ot_engine_live::service::{LiveService, LiveSettings};
use ot_engine_live::slots::SlotTable;
use ot_engine_proto::v1 as pb;
use tokio_util::sync::CancellationToken;
use tokio_util::task::TaskTracker;
use tonic::transport::{Channel, Endpoint};

use ot_engine_gpu::Governor;
use ot_engine_live::service::SessionAdmission;

use crate::gpu_glue::CardLedger;
use crate::live_cap::CardCap;
use crate::secret::Secret;

/// How often the key directory is re-read (also on SIGHUP).
const KEY_RELOAD: Duration = Duration::from_secs(60);
/// How often idle slots are swept and the slot gauges refreshed.
const SWEEP: Duration = Duration::from_secs(1);
/// Bound on one Redis call at the handshake.
const REDIS_TIMEOUT: Duration = Duration::from_secs(2);
/// Bound on connecting to the API's `LiveControl`.
const CONTROL_CONNECT: Duration = Duration::from_secs(2);

/// The parts this engine builds sessions from. Each Wave 4 lane adds its part here: the ASR
/// engines (L4-B1, L4-B2), the diarizer (L4-C), the matcher (L4-G), the archive (L4-E).
fn parts() -> LiveParts {
    LiveParts::default()
}

/// Live, when configured: the service and its router.
pub(crate) struct LiveMount {
    pub(crate) svc: Arc<LiveService>,
    pub(crate) router: axum::Router,
    redis: redis::Client,
    cap: Option<Arc<CardCap>>,
}

/// Builds the live service from `[live]`; `None` when no slot is configured or it cannot start.
pub(crate) fn mount(
    cfg: &LiveConfig,
    metrics: &Arc<EngineMetrics>,
    secret: &Secret,
    card: Option<&CardLedger>,
) -> Option<LiveMount> {
    if !cfg.enabled() {
        return None;
    }
    match build(cfg, metrics, secret, card) {
        Ok(m) => Some(m),
        Err(e) => {
            tracing::error!(error = %e, "live sessions are off");
            None
        }
    }
}

fn build(
    cfg: &LiveConfig,
    metrics: &Arc<EngineMetrics>,
    secret: &Secret,
    card: Option<&CardLedger>,
) -> Result<LiveMount, String> {
    let keys = KeySet::load(Path::new(&cfg.keys_dir)).map_err(|e| e.to_string())?;
    let redis = redis_client(cfg)?;
    let control = TonicLiveControl::new(&cfg.control_url, secret)?;
    let idle = Duration::from_millis(cfg.max_session_idle_ms);
    let slots = SlotTable::new(
        [
            (LiveEngineKind::NvidiaStreaming, cfg.max_streams),
            (LiveEngineKind::Parakeet, cfg.max_redecode_sessions.parakeet),
            (LiveEngineKind::Whisper, cfg.max_redecode_sessions.whisper),
        ],
        idle,
    );
    let cap = card.map(|c| {
        let governor: Arc<dyn Governor> = c.governor.clone();
        Arc::new(CardCap::new(cfg, &governor))
    });
    let svc = Arc::new(LiveService {
        settings: LiveSettings::new(
            &cfg.engine_name,
            cfg.allowed_origins.clone(),
            cfg.ring_s,
            idle,
        ),
        keys: Arc::new(keys),
        jti: Arc::new(RedisJtiStore::new(redis.clone(), REDIS_TIMEOUT)),
        slots,
        admission: cap
            .as_ref()
            .map(|c| Arc::clone(c) as Arc<dyn SessionAdmission>),
        parts: parts(),
        control: Arc::new(control),
        revocations: Revocations::default(),
        metrics: Arc::clone(metrics),
        shutdown: CancellationToken::new(),
    });
    svc.publish_slots();
    Ok(LiveMount {
        router: ot_engine_live::ws::router(Arc::clone(&svc)),
        svc,
        redis,
        cap,
    })
}

fn redis_client(cfg: &LiveConfig) -> Result<redis::Client, String> {
    let mut info = redis::IntoConnectionInfo::into_connection_info(cfg.redis_url.as_str())
        .map_err(|e| format!("live.redis_url: {e}"))?;
    if !cfg.redis_password_file.is_empty() {
        let pw = std::fs::read_to_string(&cfg.redis_password_file)
            .map_err(|e| format!("live.redis_password_file: {e}"))?;
        let settings = info.redis_settings().clone().set_password(pw.trim());
        info = info.set_redis_settings(settings);
    }
    redis::Client::open(info).map_err(|e| e.to_string())
}

/// The feature advertising live sessions on `kind`.
const fn feature(kind: LiveEngineKind) -> &'static str {
    match kind {
        LiveEngineKind::NvidiaStreaming => "live.nvidia_streaming",
        LiveEngineKind::Parakeet => "live.parakeet",
        LiveEngineKind::Whisper => "live.whisper",
    }
}

impl LiveMount {
    /// The `live.<kind>` features to advertise: a kind with slots and a loaded ASR engine. The
    /// API offers only these, so it never mints a token for a kind this engine cannot serve.
    pub(crate) fn features(&self) -> Vec<&'static str> {
        self.svc
            .parts
            .asr
            .iter()
            .map(|a| a.kind())
            .filter(|k| self.svc.slots.capacity(*k) > 0)
            .map(feature)
            .collect()
    }

    /// Runs the background work until `stop`: the revocation subscriber, key reloads every
    /// 60 s and on SIGHUP, and the idle-slot sweep.
    pub(crate) fn spawn_background(&self, tasks: &TaskTracker, stop: &CancellationToken) {
        tasks.spawn(revoke::listen(
            self.redis.clone(),
            self.svc.revocations.clone(),
            stop.clone(),
        ));
        tasks.spawn(reload_keys(Arc::clone(&self.svc), stop.clone()));
        if let Some(cap) = &self.cap {
            cap.spawn_gate(tasks, stop);
        }
        tasks.spawn(sweep(Arc::clone(&self.svc), stop.clone()));
    }
}

async fn reload_keys(svc: Arc<LiveService>, stop: CancellationToken) {
    let mut hup = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::hangup()).ok();
    let mut tick = tokio::time::interval(KEY_RELOAD);
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    loop {
        let hangup = async {
            match hup.as_mut() {
                Some(s) => drop(s.recv().await),
                None => std::future::pending().await,
            }
        };
        tokio::select! {
            () = stop.cancelled() => return,
            _ = tick.tick() => {}
            () = hangup => {}
        }
        match svc.keys.reload() {
            Ok(n) => tracing::debug!(keys = n, "live keys reloaded"),
            Err(e) => tracing::warn!(error = %e, "live keys not reloaded; the previous set stays"),
        }
    }
}

async fn sweep(svc: Arc<LiveService>, stop: CancellationToken) {
    let mut tick = tokio::time::interval(SWEEP);
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    loop {
        tokio::select! {
            () = stop.cancelled() => return,
            _ = tick.tick() => {}
        }
        for sid in svc.slots.sweep_idle(Instant::now()) {
            tracing::info!(%sid, "idle live slot swept");
        }
        svc.publish_slots();
    }
}

/// `LiveControl` over gRPC to the API, with the internal secret on every call.
struct TonicLiveControl {
    client: pb::live_control_service_client::LiveControlServiceClient<Channel>,
    authorization: tonic::metadata::MetadataValue<tonic::metadata::Ascii>,
}

impl TonicLiveControl {
    fn new(url: &str, secret: &Secret) -> Result<Self, String> {
        let channel = Endpoint::from_shared(url.to_owned())
            .map_err(|e| format!("live.control_url: {e}"))?
            .connect_timeout(CONTROL_CONNECT)
            .connect_lazy();
        let authorization = tonic::metadata::MetadataValue::try_from(secret.header_value())
            .map_err(|_| "the internal secret is not a valid header value".to_owned())?;
        Ok(Self {
            client: pb::live_control_service_client::LiveControlServiceClient::new(channel),
            authorization,
        })
    }

    fn request<T>(&self, body: T) -> tonic::Request<T> {
        let mut req = tonic::Request::new(body);
        req.metadata_mut()
            .insert("authorization", self.authorization.clone());
        req
    }
}

/// A refusal ends the session; anything else may be retried.
fn control_error(status: &tonic::Status) -> ControlError {
    match status.code() {
        tonic::Code::PermissionDenied | tonic::Code::NotFound | tonic::Code::Unauthenticated => {
            ControlError::Refused(status.message().to_owned())
        }
        _ => ControlError::Unavailable(status.to_string()),
    }
}

#[async_trait]
impl LiveControl for TonicLiveControl {
    async fn heartbeat(&self, session_token: &str, duration_s: f64) -> Result<(), ControlError> {
        let req = self.request(pb::HeartbeatRequest {
            session_token: session_token.to_owned(),
            duration_s,
        });
        self.client
            .clone()
            .heartbeat(req)
            .await
            .map(|_| ())
            .map_err(|s| control_error(&s))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_live_feature_is_in_the_contract() {
        for kind in LiveEngineKind::ALL {
            assert!(
                ot_engine_proto::FEATURES.contains(&feature(kind)),
                "{kind:?}"
            );
        }
    }

    #[test]
    fn only_a_refusal_ends_the_session() {
        let refused = [
            tonic::Code::PermissionDenied,
            tonic::Code::NotFound,
            tonic::Code::Unauthenticated,
        ];
        for code in refused {
            assert!(matches!(
                control_error(&tonic::Status::new(code, "x")),
                ControlError::Refused(_)
            ));
        }
        for code in [
            tonic::Code::Unavailable,
            tonic::Code::DeadlineExceeded,
            tonic::Code::Internal,
        ] {
            assert!(matches!(
                control_error(&tonic::Status::new(code, "x")),
                ControlError::Unavailable(_)
            ));
        }
    }
}
