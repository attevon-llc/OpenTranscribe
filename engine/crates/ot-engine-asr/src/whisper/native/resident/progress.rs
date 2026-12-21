//! The device thread's progress count, and the wait that measures a stall by it (module docs of
//! [`super`], "The watchdog").

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError};
use std::time::{Duration, Instant};

use super::LinkError;

/// How often a caller waiting for an answer looks at the progress count, at most.
const LOOK: Duration = Duration::from_millis(500);

/// Units of work the device thread has finished, counted by the frame that does them. Clones
/// share the count.
///
/// The CPU frames tick once per window encoded and once per decoder step; the CUDA frame never
/// ticks, so a call to it is bounded from the moment it was sent, as before.
#[derive(Debug, Clone, Default)]
pub(crate) struct Progress(Arc<AtomicU64>);

impl Progress {
    /// One more unit of work finished.
    pub(crate) fn tick(&self) {
        // Only the count's own order matters: nothing else is published through it.
        self.0.fetch_add(1, Ordering::Relaxed);
    }

    /// Units finished so far.
    pub(crate) fn count(&self) -> u64 {
        self.0.load(Ordering::Relaxed)
    }
}

/// Waits for `answer` while the device thread makes progress: [`LinkError::Stalled`] once
/// `stall` passes with no answer and no tick, [`LinkError::Gone`] when the thread dropped the
/// reply channel.
pub(super) fn wait<T>(
    answer: &Receiver<T>,
    progress: &Progress,
    stall: Duration,
) -> Result<T, LinkError> {
    let mut seen = progress.count();
    let mut since = Instant::now();
    loop {
        let left = stall.saturating_sub(since.elapsed());
        match answer.recv_timeout(left.min(LOOK)) {
            Ok(t) => return Ok(t),
            Err(RecvTimeoutError::Disconnected) => return Err(LinkError::Gone),
            Err(RecvTimeoutError::Timeout) => {
                let now = progress.count();
                if now != seen {
                    (seen, since) = (now, Instant::now());
                } else if since.elapsed() >= stall {
                    return Err(LinkError::Stalled(stall));
                }
            }
        }
    }
}
