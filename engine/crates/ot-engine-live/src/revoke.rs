//! Revocation of open sessions (§3.3 "Lifetime after connect").
//!
//! The token's `exp` bounds only the connect. Python ends an open session by publishing
//! `{"v":1,"sid":"…"}` (one session) or `{"v":1,"sub":"…"}` (every session of a user) on the
//! Redis channel `live_control`; the session closes with 4004. Each open session registers here
//! and holds a cancellation token; [`listen`] cancels the matching ones. A lookup, not a
//! broadcast, so a burst of revocations can never lag past a session.
//!
//! Pub/sub can lose a message while the subscriber reconnects; the heartbeat to Python
//! (every 10 s, `control`) is the backstop.
//!
//! Docs: <https://docs.rs/redis/1.8.4/redis/aio/struct.PubSub.html>,
//! <https://docs.rs/tokio-util/0.7.20/tokio_util/sync/struct.CancellationToken.html>.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use futures_util::StreamExt;
use serde::Deserialize;
use tokio_util::sync::CancellationToken;

/// The Redis channel Python publishes on.
pub(crate) const CHANNEL: &str = "live_control";

#[derive(Debug)]
struct Entry {
    sub: String,
    cancel: CancellationToken,
}

/// Open sessions by session uuid. Cheap to clone.
#[derive(Debug, Clone, Default)]
pub struct Revocations {
    open: Arc<Mutex<HashMap<String, Entry>>>,
}

/// Keeps a session registered; dropping it unregisters.
#[derive(Debug)]
pub(crate) struct Registration {
    table: Revocations,
    sid: String,
    cancel: CancellationToken,
}

impl Registration {
    /// Cancelled when the session is revoked.
    pub(crate) fn cancelled(&self) -> tokio_util::sync::WaitForCancellationFuture<'_> {
        self.cancel.cancelled()
    }
}

impl Drop for Registration {
    fn drop(&mut self) {
        self.table.lock().remove(&self.sid);
    }
}

/// A `live_control` message.
#[derive(Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Message {
    v: u32,
    #[serde(default)]
    sid: Option<String>,
    #[serde(default)]
    sub: Option<String>,
}

impl Revocations {
    /// Registers session `sid` of user `sub`.
    #[must_use]
    pub(crate) fn register(&self, sid: &str, sub: &str) -> Registration {
        let cancel = CancellationToken::new();
        self.lock().insert(
            sid.to_owned(),
            Entry {
                sub: sub.to_owned(),
                cancel: cancel.clone(),
            },
        );
        Registration {
            table: self.clone(),
            sid: sid.to_owned(),
            cancel,
        }
    }

    /// Applies one `live_control` payload; returns how many sessions it revoked. A payload
    /// that is not a v1 message is ignored with a warning.
    pub fn apply(&self, payload: &[u8]) -> usize {
        let msg = match serde_json::from_slice::<Message>(payload) {
            Ok(m) if m.v == 1 => m,
            Ok(m) => {
                tracing::warn!(
                    v = m.v,
                    "live_control message of an unknown version ignored"
                );
                return 0;
            }
            Err(e) => {
                tracing::warn!(error = %e, "malformed live_control message ignored");
                return 0;
            }
        };
        let open = self.lock();
        let mut n = 0;
        for (sid, e) in open.iter() {
            let hit = msg.sid.as_deref() == Some(sid.as_str())
                || msg.sub.as_deref() == Some(e.sub.as_str());
            if hit {
                e.cancel.cancel();
                n += 1;
            }
        }
        n
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, HashMap<String, Entry>> {
        self.open.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// Subscribes to `CHANNEL` and applies every message until `shutdown`, reconnecting with a
/// capped backoff (1 s doubling to 30 s).
pub async fn listen(client: redis::Client, table: Revocations, shutdown: CancellationToken) {
    let mut backoff = Duration::from_secs(1);
    loop {
        let run = async {
            let mut pubsub = client.get_async_pubsub().await?;
            pubsub.subscribe(CHANNEL).await?;
            tracing::info!(channel = CHANNEL, "live revocations subscribed");
            let mut stream = pubsub.into_on_message();
            while let Some(msg) = stream.next().await {
                table.apply(msg.get_payload_bytes());
            }
            Ok::<(), redis::RedisError>(())
        };
        tokio::select! {
            () = shutdown.cancelled() => return,
            res = run => {
                match res {
                    Ok(()) => tracing::warn!("live revocation stream ended; reconnecting"),
                    Err(e) => tracing::warn!(error = %e, "live revocation subscriber failed; reconnecting"),
                }
            }
        }
        tokio::select! {
            () = shutdown.cancelled() => return,
            () = tokio::time::sleep(backoff) => {}
        }
        backoff = (backoff * 2).min(Duration::from_secs(30));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_sid_or_sub_message_cancels_only_its_sessions() {
        let t = Revocations::default();
        let a = t.register("s1", "u1");
        let b = t.register("s2", "u1");
        let c = t.register("s3", "u2");
        assert_eq!(t.apply(br#"{"v":1,"sid":"s3"}"#), 1);
        assert!(c.cancel.is_cancelled() && !a.cancel.is_cancelled());
        assert_eq!(t.apply(br#"{"v":1,"sub":"u1"}"#), 2);
        assert!(a.cancel.is_cancelled() && b.cancel.is_cancelled());
        assert_eq!(t.apply(br#"{"v":2,"sid":"s1"}"#), 0);
        assert_eq!(t.apply(b"not json"), 0);
        drop(a);
        assert_eq!(t.lock().len(), 2);
    }
}
