//! The engine's side of `LiveControl` (§3.5): engine → Python calls.
//!
//! Only `ot-engine-server` may depend on the generated proto types (plan W1 §2.1 layering), so
//! this crate defines the calls as a trait and the server implements it over the tonic client.
//! Every call carries the session's live token; Python checks it and answers `refused` once the
//! session row is no longer `minted`, `open` or `ending`, which ends the session `revoked`.
//!
//! [`with_retry`] is the one timeout-and-retry policy every call goes through: a timeout per
//! attempt (2 s by default, 10 s for the centroid stream of L4-G) and a bounded number of
//! attempts with doubling backoff, retrying only what may succeed on a second try. Any error type
//! that is [`Retryable`] can use it; the voiceprint calls (L4-G) do.

use std::future::Future;
use std::time::Duration;

use async_trait::async_trait;

use crate::parts::ArchiveOutcome;
use crate::protocol::EndReason;
use crate::segments::FinalSegment;

/// Why a `LiveControl` call failed.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum ControlError {
    /// Python refused the token or the session (not retried; the session ends `revoked`).
    #[error("refused by the API: {0}")]
    Refused(String),
    /// Unreachable, timed out or failed in a way a retry may fix.
    #[error("LiveControl unavailable: {0}")]
    Unavailable(String),
}

/// What `SessionEnded` carries (plan W4 §3.5).
#[derive(Debug, Clone, PartialEq)]
pub struct SessionEnd {
    /// Why the session ended.
    pub reason: EndReason,
    /// Session length, seconds.
    pub duration_s: f64,
    /// The archive; [`ArchiveOutcome::none`] when there is none.
    pub archive: ArchiveOutcome,
    /// The segments no acknowledged checkpoint carried, or every segment from the first one
    /// that changed after it was sent (the relabel rule, `segments` module docs).
    pub tail: Vec<FinalSegment>,
    /// The ASR provider, e.g. `ot-engine/live`.
    pub asr_provider: String,
    /// The ASR model that served the session; empty with none.
    pub asr_model: String,
    /// The engine's version.
    pub engine_version: String,
}

/// What a `Checkpoint` carries (plan W4 §13.3). The archive's upload state is not sent: the API
/// reads unfinished uploads from the bucket, which is the truth (`archive_recovery.py`).
#[derive(Debug, Clone, PartialEq)]
pub struct Checkpoint {
    /// From 1, one more for every new checkpoint; a retry repeats it (the API keeps the first).
    pub seq: u64,
    /// Session length so far, seconds.
    pub duration_s: f64,
    /// The finished segments since the previous checkpoint (`segments` module docs).
    pub segments: Vec<FinalSegment>,
}

/// Bound and retries of one `Checkpoint` call: an attempt answers within 5 s or is retried, three
/// attempts in all. A checkpoint that still fails is sent again, same `seq`, on the next tick.
/// The server also sends the attempt bound to the API as the call's gRPC deadline.
pub const CHECKPOINT_RETRY: RetryPolicy = RetryPolicy {
    timeout: Duration::from_secs(5),
    attempts: 3,
    backoff: Duration::from_millis(200),
};

/// The engine → Python calls the session loop makes. L4-E and L4-G add theirs.
#[async_trait]
pub trait LiveControl: Send + Sync {
    /// `Heartbeat`: the session is open, `duration_s` long.
    ///
    /// # Errors
    ///
    /// [`ControlError`].
    async fn heartbeat(&self, session_token: &str, duration_s: f64) -> Result<(), ControlError>;

    /// `Checkpoint`: finished segments so far. Idempotent on `(session, seq)` on the API's side,
    /// so a retry is safe.
    ///
    /// # Errors
    ///
    /// [`ControlError`].
    async fn checkpoint(
        &self,
        session_token: &str,
        checkpoint: &Checkpoint,
    ) -> Result<(), ControlError>;

    /// `SessionEnded`: the session is over. Idempotent on the API's side, so a retry is safe.
    ///
    /// # Errors
    ///
    /// [`ControlError`].
    async fn session_ended(
        &self,
        session_token: &str,
        ended: &SessionEnd,
    ) -> Result<(), ControlError>;
}

/// Timeout and retry of one call.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RetryPolicy {
    /// Bound on each attempt.
    pub timeout: Duration,
    /// Attempts in total (at least one).
    pub attempts: u32,
    /// Wait before the second attempt; doubled for each later one.
    pub backoff: Duration,
}

impl Default for RetryPolicy {
    fn default() -> Self {
        Self {
            timeout: Duration::from_secs(2),
            attempts: 3,
            backoff: Duration::from_millis(100),
        }
    }
}

/// What [`with_retry`] needs to know of an error type.
pub trait Retryable: Sized {
    /// The error of an attempt that did not answer in time.
    fn timed_out() -> Self;
    /// Whether a second attempt may succeed.
    fn retryable(&self) -> bool;
}

impl Retryable for ControlError {
    fn timed_out() -> Self {
        Self::Unavailable("timed out".to_owned())
    }

    fn retryable(&self) -> bool {
        matches!(self, Self::Unavailable(_))
    }
}

/// Runs `call` under `policy`: each attempt bounded by the timeout, a [`Retryable::retryable`]
/// error retried, any other returned at once.
///
/// # Errors
///
/// The last attempt's error.
pub async fn with_retry<T, E, F, Fut>(policy: RetryPolicy, mut call: F) -> Result<T, E>
where
    E: Retryable,
    F: FnMut() -> Fut,
    Fut: Future<Output = Result<T, E>>,
{
    let mut wait = policy.backoff;
    let mut last = E::timed_out();
    for attempt in 0..policy.attempts.max(1) {
        if attempt > 0 {
            tokio::time::sleep(wait).await;
            wait = wait.saturating_mul(2);
        }
        match tokio::time::timeout(policy.timeout, call()).await {
            Ok(Ok(v)) => return Ok(v),
            Ok(Err(e)) if !e.retryable() => return Err(e),
            Ok(Err(e)) => last = e,
            Err(_) => last = E::timed_out(),
        }
    }
    Err(last)
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicU32, Ordering};

    use super::*;

    #[tokio::test(start_paused = true)]
    async fn a_hung_call_is_retried_then_reported_and_a_refusal_is_not_retried() {
        let calls = AtomicU32::new(0);
        let r: Result<(), _> = with_retry(RetryPolicy::default(), || {
            calls.fetch_add(1, Ordering::SeqCst);
            std::future::pending()
        })
        .await;
        assert_eq!(r, Err(ControlError::Unavailable("timed out".to_owned())));
        assert_eq!(calls.load(Ordering::SeqCst), 3);

        let calls = AtomicU32::new(0);
        let r: Result<(), _> = with_retry(RetryPolicy::default(), || {
            calls.fetch_add(1, Ordering::SeqCst);
            async { Err(ControlError::Refused("ended".to_owned())) }
        })
        .await;
        assert!(matches!(r, Err(ControlError::Refused(_))));
        assert_eq!(calls.load(Ordering::SeqCst), 1);
    }
}
