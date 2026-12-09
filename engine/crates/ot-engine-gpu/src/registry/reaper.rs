//! The idle reaper of a registry: one thread that unloads every lazy model of the card unused for
//! longer than a limit ([`ModelRegistry::evict_idle`]), without waiting for another load to need
//! the room. Every holder of a lazy model that wants idle eviction (the text encoders, the live
//! streaming model) shares the one reaper of its registry ([`ModelRegistry::idle_reaper`]); it
//! stops when the last holder drops it.

use std::sync::{Mutex, PoisonError, mpsc};
use std::time::Duration;

use super::ModelRegistry;

/// How often the reaper looks at the registry (at most; a shorter idle limit is looked at as
/// often as it is long).
const REAP_EVERY: Duration = Duration::from_secs(30);

/// The thread that unloads idle lazy models; it stops when the last holder drops it.
#[derive(Debug)]
pub struct IdleReaper {
    idle: Duration,
    stop: Mutex<Option<mpsc::Sender<()>>>,
}

impl IdleReaper {
    pub(super) fn spawn(registry: ModelRegistry, idle: Duration) -> std::io::Result<Self> {
        let (stop, stopped) = mpsc::channel::<()>();
        std::thread::Builder::new()
            .name("ot-idle-reaper".into())
            .spawn(move || {
                while let Err(mpsc::RecvTimeoutError::Timeout) =
                    stopped.recv_timeout(REAP_EVERY.min(idle))
                {
                    // Each unload logs its own line (reason "idle"); the trim catches blocks whose
                    // frees the device had not reached when their unload trimmed.
                    drop(registry.evict_idle(idle));
                    registry.release_unused();
                }
            })?;
        Ok(Self {
            idle,
            stop: Mutex::new(Some(stop)),
        })
    }

    /// The idle limit the reaper unloads after.
    pub fn idle(&self) -> Duration {
        self.idle
    }
}

impl Drop for IdleReaper {
    fn drop(&mut self) {
        drop(
            self.stop
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .take(),
        );
    }
}
