//! Test seams around the device thread's builds (feature `test-fakes`): count the frames built
//! and dropped, fail the next build, or hold it until the test lets it go. Production code never
//! builds through them; [`super::NativeWhisper::start_probed`] is the only way in.

use std::collections::VecDeque;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver, SyncSender};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use super::resident::{Device, Exit, Progress, Resident};

/// The longest a held build waits for the test to let it go.
const HOLD_LIMIT: Duration = Duration::from_secs(60);

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

#[derive(Debug, Default)]
struct Seams {
    builds: AtomicUsize,
    drops: AtomicUsize,
    failures: Mutex<VecDeque<String>>,
    holds: Mutex<VecDeque<Receiver<()>>>,
}

/// What a test sees of the device thread's builds. Clones share the counts.
#[derive(Debug, Clone, Default)]
pub struct DeviceProbe(Arc<Seams>);

impl DeviceProbe {
    /// Frames built and served.
    #[must_use]
    pub fn builds(&self) -> usize {
        self.0.builds.load(Ordering::SeqCst)
    }

    /// Frames dropped after serving.
    #[must_use]
    pub fn drops(&self) -> usize {
        self.0.drops.load(Ordering::SeqCst)
    }

    /// The next build fails with `reason` before it allocates anything.
    pub fn fail_next_build(&self, reason: &str) {
        lock(&self.0.failures).push_back(reason.to_owned());
    }

    /// The next build waits until the returned sender sends or is dropped (at most a minute).
    #[must_use]
    pub fn hold_next_build(&self) -> SyncSender<()> {
        let (release, held) = mpsc::sync_channel(1);
        lock(&self.0.holds).push_back(held);
        release
    }
}

/// A frame builder with the probe's seams around it.
pub(crate) struct Probed<D> {
    device: D,
    probe: DeviceProbe,
}

impl<D> Probed<D> {
    pub(crate) fn new(device: D, probe: DeviceProbe) -> Self {
        Self { device, probe }
    }
}

impl<D: Device> Device for Probed<D> {
    fn with_resident(
        &mut self,
        budget: Option<u64>,
        progress: &Progress,
        serve: &mut dyn FnMut(&mut dyn Resident) -> Exit,
    ) -> Result<Exit, String> {
        let hold = lock(&self.probe.0.holds).pop_front();
        if let Some(held) = hold {
            // Released by a send or by the sender being dropped; either way the build goes on.
            let _ = held.recv_timeout(HOLD_LIMIT);
        }
        let failure = lock(&self.probe.0.failures).pop_front();
        if let Some(reason) = failure {
            return Err(reason);
        }
        let seams = Arc::clone(&self.probe.0);
        let exit = self.device.with_resident(budget, progress, &mut |exec| {
            seams.builds.fetch_add(1, Ordering::SeqCst);
            serve(exec)
        })?;
        self.probe.0.drops.fetch_add(1, Ordering::SeqCst);
        Ok(exit)
    }
}
