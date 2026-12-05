//! Readiness state machine and the fault latch [MP §3.8].
//!
//! `Starting → Ready → Draining`, and `Faulted(reason)` from any state. `Faulted` is sticky:
//! the process exits after its drain and the container restart policy starts a fresh one.
//! The state travels in a `tokio::sync::watch` channel so admission reads it without waiting
//! and the server, the registry and `/readyz` all observe the same value.

use std::sync::Arc;

use tokio::sync::watch;

/// Exit code of a process that stopped because its fault latch tripped (`EX_TEMPFAIL` in
/// `sysexits.h`): "temporary failure, retry". The container's restart policy restarts it.
pub const FAULT_EXIT_CODE: i32 = 75;

/// Where the engine is in its life.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ReadyState {
    /// Loading and verifying models; refuses work.
    Starting,
    /// Serving.
    Ready,
    /// SIGTERM received: finishing in-flight work, refusing new work.
    Draining,
    /// A sticky fault (e.g. a CUDA error poisoned the context). Refuses work, then exits 75.
    Faulted(String),
}

/// The shared readiness state. Cheap to clone.
#[derive(Debug, Clone)]
pub struct Readiness {
    tx: Arc<watch::Sender<ReadyState>>,
}

impl Default for Readiness {
    fn default() -> Self {
        Self::new()
    }
}

impl Readiness {
    /// A new state machine in `Starting`.
    #[must_use]
    pub fn new() -> Self {
        Self {
            tx: Arc::new(watch::Sender::new(ReadyState::Starting)),
        }
    }

    /// The current state.
    #[must_use]
    pub fn state(&self) -> ReadyState {
        self.tx.borrow().clone()
    }

    /// True only in `Ready` (`/readyz` is 200).
    #[must_use]
    pub fn is_ready(&self) -> bool {
        matches!(*self.tx.borrow(), ReadyState::Ready)
    }

    /// A receiver that observes every later transition.
    #[must_use]
    pub fn subscribe(&self) -> watch::Receiver<ReadyState> {
        self.tx.subscribe()
    }

    /// `Starting → Ready`. Returns false (and changes nothing) from any other state.
    pub fn set_ready(&self) -> bool {
        self.tx.send_if_modified(|s| {
            if *s == ReadyState::Starting {
                *s = ReadyState::Ready;
                true
            } else {
                false
            }
        })
    }

    /// `Starting | Ready → Draining`. Returns false from `Draining` or `Faulted`.
    pub fn start_draining(&self) -> bool {
        self.tx.send_if_modified(|s| {
            if matches!(s, ReadyState::Starting | ReadyState::Ready) {
                *s = ReadyState::Draining;
                true
            } else {
                false
            }
        })
    }

    /// The latch a model runner trips on a sticky error.
    #[must_use]
    pub fn fault_latch(&self) -> FaultLatch {
        FaultLatch {
            readiness: self.clone(),
        }
    }

    /// Waits until the state is `Faulted` and returns its reason.
    pub async fn faulted(&self) -> String {
        let mut rx = self.subscribe();
        loop {
            if let ReadyState::Faulted(reason) = &*rx.borrow_and_update() {
                return reason.clone();
            }
            if rx.changed().await.is_err() {
                // The sender lives in `self`, so this cannot happen while `self` exists;
                // waiting forever is the correct reading of "never faulted".
                std::future::pending::<()>().await;
            }
        }
    }
}

/// Trips the engine into `Faulted`. Cheap to clone; the first reason wins.
#[derive(Debug, Clone)]
pub struct FaultLatch {
    readiness: Readiness,
}

impl FaultLatch {
    /// Moves to `Faulted(reason)` unless already faulted. Returns true if this call tripped it.
    pub fn trip(&self, reason: impl Into<String>) -> bool {
        let reason = reason.into();
        self.readiness.tx.send_if_modified(|s| {
            if matches!(s, ReadyState::Faulted(_)) {
                false
            } else {
                *s = ReadyState::Faulted(reason);
                true
            }
        })
    }

    /// True once tripped.
    #[must_use]
    pub fn is_tripped(&self) -> bool {
        matches!(self.readiness.state(), ReadyState::Faulted(_))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn transitions_follow_the_state_machine() {
        let r = Readiness::new();
        assert!(!r.is_ready());
        assert!(r.set_ready());
        assert!(r.is_ready());
        assert!(!r.set_ready());
        assert!(r.start_draining());
        assert!(!r.set_ready(), "draining never returns to ready");
        assert_eq!(r.state(), ReadyState::Draining);
    }

    #[test]
    fn fault_is_sticky_and_first_reason_wins() {
        let r = Readiness::new();
        r.set_ready();
        let latch = r.fault_latch();
        assert!(latch.trip("cuda: illegal address"));
        assert!(!latch.trip("second"));
        assert!(!r.start_draining());
        assert_eq!(
            r.state(),
            ReadyState::Faulted("cuda: illegal address".into())
        );
    }

    #[tokio::test]
    async fn faulted_resolves_with_the_reason() {
        let r = Readiness::new();
        let waiter = tokio::spawn({
            let r = r.clone();
            async move { r.faulted().await }
        });
        tokio::task::yield_now().await;
        r.fault_latch().trip("boom");
        assert_eq!(waiter.await.unwrap(), "boom");
    }
}
