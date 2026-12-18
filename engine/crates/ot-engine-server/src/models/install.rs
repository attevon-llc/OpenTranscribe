//! One model set installed from the admin surface (`AdminService.InstallModelSet`) as a
//! background job.
//!
//! The steps are the ones `scripts/ops/download-models.sh` runs for a set, through the same functions:
//! [`pull::pull_watched`] (each file at the pinned revision, checked against its pinned size and
//! sha256; a file already on disk with its pin is kept, so a second install resumes),
//! [`convert::convert_set`], `export::export_provisioned` for a `<model>-native` set, then
//! [`provision::verify`], which re-hashes the set and writes the marker. A set whose licence has
//! no acceptance on record is refused before anything is fetched: the acceptance is the record the
//! API appends when an administrator accepts the licence ([`acceptance::is_accepted`]), never one
//! this module writes. One install runs at a time, as one download did in the API before.
//!
//! Once a set verifies, the installer hands it to the [`Activate`] hooks the registrations left
//! (`asr::activate`): one that serves the set's model registers it with the running engine, under
//! the card's model registry and its VRAM budget like a model found at start, and the model is
//! served at once ([`Installer::activated`]). A set no hook serves (a live streaming set, whose
//! slots are sized at start) is on disk and served from the next start. [`Installer::state`] says
//! what is on disk.
//!
//! [`Installer::uninstall`] removes an optional set: the hooks withdraw its model from the running
//! engine first (refused while it loads or has work), then its files and its line in the marker go.

use std::collections::{BTreeMap, BTreeSet};
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, PoisonError};

use ot_engine_config::NativeWeights;
use tokio::task::JoinHandle;

use super::manifest::Manifest;
use super::provision::{self, State, Status};
use super::pull::{self, PullOptions, Watch};
use super::{ModelsError, acceptance, convert};

mod precision;
mod uninstall;

pub use uninstall::Kept;

/// The suffix of a set holding a Whisper checkpoint the native runtime exports from.
const NATIVE_SUFFIX: &str = "-native";

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// The step an install is at, or how it ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Phase {
    /// Downloading.
    Pulling,
    /// Making the files the set derives from its pulled ones.
    Converting,
    /// Exporting a Whisper checkpoint into the native runtime's layout.
    Exporting,
    /// Re-hashing and writing the marker.
    Verifying,
    /// Done.
    Installed,
    /// Ended with an error.
    Failed,
    /// Stopped by [`Installer::cancel`].
    Cancelled,
}

impl Phase {
    /// Whether the install has ended.
    #[must_use]
    pub(crate) const fn ended(self) -> bool {
        matches!(self, Self::Installed | Self::Failed | Self::Cancelled)
    }
}

/// Why an install failed, as the API reports it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Failure {
    /// The network, the hub, an HTTP status.
    Download,
    /// A file that is not its pin.
    Mismatch,
    /// No acceptance of the licence on record.
    Licence,
    /// No space left on the device.
    DiskFull,
    /// The models directory is not writable.
    NotWritable,
    /// A conversion or a Whisper export.
    Convert,
    /// Anything else.
    Other,
}

impl Failure {
    /// The kind of `error`.
    #[must_use]
    pub(crate) fn of(error: &ModelsError) -> Self {
        match error {
            ModelsError::Download { .. } => Self::Download,
            ModelsError::Mismatch { .. } | ModelsError::Missing { .. } => Self::Mismatch,
            ModelsError::LicenceNotAccepted { .. } => Self::Licence,
            ModelsError::Convert(_) | ModelsError::Export(_) | ModelsError::NotConverted { .. } => {
                Self::Convert
            }
            ModelsError::Io { source, .. } => match source.kind() {
                ErrorKind::StorageFull => Self::DiskFull,
                ErrorKind::PermissionDenied | ErrorKind::ReadOnlyFilesystem => Self::NotWritable,
                _ => Self::Other,
            },
            _ => Self::Other,
        }
    }
}

/// Registers a newly installed set with the running engine.
pub trait Activate: Send + Sync {
    /// Serves the model of `set` now: `Ok(Some(model id))` when this hook serves it (also when it
    /// already did), `Ok(None)` when the set is not this hook's, `Err` with the reason it could
    /// not be registered. Called on the blocking pool after the set verified.
    ///
    /// # Errors
    ///
    /// The reason the model could not be registered (its files, the card).
    fn activate(&self, set: &str) -> Result<Option<String>, String>;

    /// Stops serving the model of `set`, whose files are about to be removed: `Ok(Some(model
    /// id))` when this hook served it and no longer does, `Ok(None)` when the set is not this
    /// hook's or it does not serve it, `Err` with the reason it must stay (loading, in use, the
    /// family's default). Called on the blocking pool.
    ///
    /// # Errors
    ///
    /// Why the model cannot be withdrawn now.
    fn deactivate(&self, set: &str) -> Result<Option<String>, String>;
}

/// An install as a reader sees it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct JobView {
    /// Its step, or how it ended.
    pub phase: Phase,
    /// Bytes on disk with their pin, or downloaded so far.
    pub bytes_done: u64,
    /// Sum of the pinned sizes of the set's files.
    pub bytes_total: u64,
    /// Steps of the current phase done, for a phase that counts them (the tensors an export
    /// stores); 0 of 0 otherwise.
    pub step_done: u64,
    /// Steps of the current phase in all; 0 when the phase counts none.
    pub step_total: u64,
    /// Why it failed, with the error for logs.
    pub failure: Option<(Failure, String)>,
}

/// Why an install was not started.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum Refused {
    /// The manifest has no such set.
    #[error("no model set named `{0}` in the manifest")]
    UnknownSet(String),
    /// The set's licence has no acceptance on record.
    #[error("{0}")]
    Licence(String),
    /// Another set is installing.
    #[error("model set `{0}` is installing; one install runs at a time")]
    Busy(String),
    /// A set is being removed.
    #[error("a model set is being removed; install it once that is done")]
    Removing,
    /// The set is not installed (verified), so its precision cannot be chosen.
    #[error("model set `{0}` is not installed; install it first")]
    NotInstalled(String),
    /// The set, or this engine, does not serve the precision asked for.
    #[error("{0}")]
    Unsupported(String),
}

struct Job {
    progress: Mutex<(Phase, Option<(Failure, String)>)>,
    bytes_done: AtomicU64,
    bytes_total: u64,
    /// `(done, total)` steps of the phase, one word so a reader never sees one updated without
    /// the other ([`pack_steps`]).
    steps: AtomicU64,
    cancel: AtomicBool,
}

impl Job {
    fn view(&self) -> JobView {
        let (phase, failure) = self
            .progress
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone();
        let (step_done, step_total) = unpack_steps(self.steps.load(Ordering::Relaxed));
        JobView {
            phase,
            bytes_done: self.bytes_done.load(Ordering::Relaxed),
            step_done,
            step_total,
            bytes_total: self.bytes_total,
            failure,
        }
    }

    fn set(&self, phase: Phase, failure: Option<(Failure, String)>) {
        self.steps.store(0, Ordering::Relaxed);
        *self.progress.lock().unwrap_or_else(PoisonError::into_inner) = (phase, failure);
    }

    fn phase(&self) -> Phase {
        self.progress
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .0
    }
}

/// The installs of one models root.
pub struct Installer {
    root: PathBuf,
    manifest: Arc<Manifest>,
    options: PullOptions,
    weights: NativeWeights,
    jobs: Mutex<BTreeMap<String, Arc<Job>>>,
    activators: Vec<Arc<dyn Activate>>,
    activated: Mutex<BTreeSet<String>>,
    withdrawn: Mutex<BTreeSet<String>>,
    removing: AtomicBool,
    slot_model: String,
    slot_started: NativeWeights,
    served: super::precision::StartedAt,
    lane: super::precision::Lane,
    pending: Mutex<BTreeSet<String>>,
}

impl std::fmt::Debug for Installer {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Installer")
            .field("root", &self.root)
            .finish_non_exhaustive()
    }
}

impl Installer {
    /// The installer of `root` for `manifest`, downloading with `options` and exporting a Whisper
    /// checkpoint for an engine whose `native.weights` is `weights`.
    #[must_use]
    pub fn new(
        root: PathBuf,
        manifest: Manifest,
        options: PullOptions,
        weights: NativeWeights,
    ) -> Self {
        Self {
            root,
            manifest: Arc::new(manifest),
            options,
            weights,
            jobs: Mutex::new(BTreeMap::new()),
            activators: Vec::new(),
            activated: Mutex::new(BTreeSet::new()),
            withdrawn: Mutex::new(BTreeSet::new()),
            removing: AtomicBool::new(false),
            slot_model: String::new(),
            slot_started: weights,
            served: super::precision::StartedAt::default(),
            lane: super::precision::Lane::Cuda { int8: false },
            pending: Mutex::new(BTreeSet::new()),
        }
    }

    /// The installer with the hooks that register an installed set with the running engine.
    #[must_use]
    pub fn with_activators(mut self, activators: Vec<Arc<dyn Activate>>) -> Self {
        self.activators = activators;
        self
    }

    /// The model ids registered with the running engine by an install since it started.
    #[must_use]
    pub fn activated(&self) -> Vec<String> {
        lock(&self.activated).iter().cloned().collect()
    }

    /// The model ids the running engine stopped serving because their set was removed.
    #[must_use]
    pub fn withdrawn(&self) -> Vec<String> {
        lock(&self.withdrawn).iter().cloned().collect()
    }

    /// The installer of `root` for the embedded manifest, downloading as `ot-engine models pull`
    /// does ([`PullOptions::from_env`]).
    ///
    /// # Errors
    ///
    /// The embedded manifest does not parse.
    pub(crate) fn from_env(root: PathBuf, weights: NativeWeights) -> Result<Self, ModelsError> {
        Ok(Self::new(
            root,
            Manifest::embedded()?,
            PullOptions::from_env(),
            weights,
        ))
    }

    /// The models root.
    #[must_use]
    pub(crate) fn root(&self) -> &Path {
        &self.root
    }

    /// The manifest.
    #[must_use]
    pub fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn jobs(&self) -> std::sync::MutexGuard<'_, BTreeMap<String, Arc<Job>>> {
        self.jobs.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The install of `set` in progress, or the last one that ended.
    #[must_use]
    pub fn job(&self, set: &str) -> Option<JobView> {
        self.jobs().get(set).map(|j| j.view())
    }

    /// What is on disk of `set`: [`provision::evaluate`], and for a `<model>-native` set also the
    /// FP16 export every native Whisper model is served from.
    #[must_use]
    pub fn state(&self, set: &str) -> Status {
        let status = provision::evaluate(&self.root, &self.manifest, set);
        match (status.state, set.strip_suffix(NATIVE_SUFFIX)) {
            (State::Verified, Some(model)) if !self.exported(set, model) => Status {
                state: State::Unverified,
                reason: format!("set `{set}` is verified but not exported; install it again"),
            },
            _ => status,
        }
    }

    #[cfg(feature = "whisper-cpu")]
    fn exported(&self, set: &str, model: &str) -> bool {
        self.manifest
            .set(set)
            .is_ok_and(|s| super::export::is_exported(&self.root, model, &s.revision))
    }

    #[cfg(not(feature = "whisper-cpu"))]
    fn exported(&self, _set: &str, _model: &str) -> bool {
        false
    }

    /// Starts installing `set` on the current Tokio runtime and returns the job as it starts, with
    /// the handle of the task (an RPC drops it; the task runs on).
    ///
    /// # Errors
    ///
    /// [`Refused`] for an unknown set, a licence not accepted, or another install in progress.
    pub fn start(self: &Arc<Self>, set: &str) -> Result<(JobView, JoinHandle<()>), Refused> {
        let pinned = self
            .manifest
            .set(set)
            .map_err(|_| Refused::UnknownSet(set.to_owned()))?;
        if !acceptance::is_accepted(&self.root, set, pinned)
            && let Some(e) = ModelsError::not_accepted(set, pinned)
        {
            return Err(Refused::Licence(e.to_string()));
        }
        let job = self.begin(set, pinned.files.iter().map(|f| f.size).sum())?;
        let view = job.view();
        let this = Arc::clone(self);
        let name = set.to_owned();
        let handle = tokio::spawn(async move {
            let outcome = this.steps(&name, &job).await;
            Self::finish(&name, &job, outcome);
        });
        Ok((view, handle))
    }

    /// Registers a new job of `set`, unless another install or a removal runs.
    fn begin(&self, set: &str, bytes_total: u64) -> Result<Arc<Job>, Refused> {
        let mut jobs = self.jobs();
        if let Some((name, _)) = jobs.iter().find(|(_, j)| !j.phase().ended()) {
            return Err(Refused::Busy(name.clone()));
        }
        if self.removing.load(Ordering::Acquire) {
            return Err(Refused::Removing);
        }
        let job = Arc::new(Job {
            progress: Mutex::new((Phase::Pulling, None)),
            bytes_done: AtomicU64::new(0),
            bytes_total,
            steps: AtomicU64::new(0),
            cancel: AtomicBool::new(false),
        });
        jobs.insert(set.to_owned(), Arc::clone(&job));
        Ok(job)
    }

    /// Ends `job` as its steps ended.
    fn finish(name: &str, job: &Job, outcome: Result<(), ModelsError>) {
        match outcome {
            Ok(()) => job.set(Phase::Installed, None),
            Err(ModelsError::Cancelled) => job.set(Phase::Cancelled, None),
            Err(e) => {
                tracing::warn!(set = %name, error = %e, "a model set job failed");
                job.set(Phase::Failed, Some((Failure::of(&e), e.to_string())));
            }
        }
    }

    /// Asks the install of `set` to stop at its next chunk or step; false when it is not running.
    pub fn cancel(&self, set: &str) -> bool {
        self.jobs()
            .get(set)
            .filter(|j| !j.phase().ended())
            .is_some_and(|j| {
                j.cancel.store(true, Ordering::Relaxed);
                true
            })
    }

    async fn steps(&self, name: &str, job: &Arc<Job>) -> Result<(), ModelsError> {
        let counter = Arc::clone(job);
        let on_bytes = move |n: u64| {
            counter.bytes_done.fetch_add(n, Ordering::Relaxed);
        };
        let watch = Watch {
            on_bytes: &on_bytes,
            cancel: &job.cancel,
        };
        pull::pull_watched(&self.root, &self.manifest, name, &self.options, &watch).await?;
        self.step(job, Phase::Converting, name, |root, m, set, _, _| {
            convert::convert_set(root, m, set).map(|_| ())
        })
        .await?;
        if name.ends_with(NATIVE_SUFFIX) {
            self.step(job, Phase::Exporting, name, export).await?;
        }
        self.step(job, Phase::Verifying, name, |root, m, set, _, _| {
            provision::verify(root, m, set).map(|_| ())
        })
        .await?;
        self.activate(name).await;
        Ok(())
    }

    /// Hands a verified set to the hooks. A hook's failure does not fail the install: the files are
    /// verified, and the next start serves them.
    async fn activate(&self, name: &str) {
        let (hooks, set) = (self.activators.clone(), name.to_owned());
        let served = tokio::task::spawn_blocking(move || {
            hooks.iter().find_map(|h| match h.activate(&set) {
                Ok(served) => served,
                Err(reason) => {
                    tracing::warn!(%set, %reason, "an installed model set is served from the next start");
                    None
                }
            })
        })
        .await;
        match served {
            Ok(Some(model)) => {
                tracing::info!(set = %name, %model, "an installed model set is served now");
                lock(&self.withdrawn).remove(&model);
                lock(&self.activated).insert(model);
            }
            Ok(None) => {}
            Err(e) => {
                tracing::warn!(set = %name, error = %e, "registering an installed set failed")
            }
        }
    }

    /// Runs one blocking step off the runtime's workers, after a last look at the cancel flag.
    async fn step(
        &self,
        job: &Arc<Job>,
        phase: Phase,
        name: &str,
        work: Work,
    ) -> Result<(), ModelsError> {
        if job.cancel.load(Ordering::Relaxed) {
            return Err(ModelsError::Cancelled);
        }
        job.set(phase, None);
        let (root, manifest, set, weights) = (
            self.root.clone(),
            Arc::clone(&self.manifest),
            name.to_owned(),
            self.weights,
        );
        let counter = Arc::clone(job);
        tokio::task::spawn_blocking(move || {
            let progress = move |done: u64, total: u64| {
                counter
                    .steps
                    .store(pack_steps(done, total), Ordering::Relaxed);
            };
            work(&root, &manifest, &set, weights, &progress)
        })
        .await
        .map_err(|e| ModelsError::io("an install step", std::io::Error::other(e)))?
    }
}

/// A step's progress callback: `(steps done, steps in all)`.
type StepProgress<'a> = &'a (dyn Fn(u64, u64) + Sync);

/// `(done, total)` in one word: `done` in the high half, `total` in the low, each held to
/// `u32::MAX` (an export counts its tensors).
fn pack_steps(done: u64, total: u64) -> u64 {
    let half = |n: u64| n.min(u64::from(u32::MAX));
    (half(done) << 32) | half(total)
}

/// The `(done, total)` of [`pack_steps`].
const fn unpack_steps(word: u64) -> (u64, u64) {
    (word >> 32, word & 0xFFFF_FFFF)
}

/// One blocking step of a job.
type Work = fn(&Path, &Manifest, &str, NativeWeights, StepProgress<'_>) -> Result<(), ModelsError>;

#[cfg(feature = "whisper-cpu")]
fn export(
    root: &Path,
    manifest: &Manifest,
    set: &str,
    weights: NativeWeights,
    progress: StepProgress<'_>,
) -> Result<(), ModelsError> {
    let model = set.strip_suffix(NATIVE_SUFFIX).unwrap_or(set);
    super::export::export_provisioned(root, manifest, model, weights, progress).map(|_| ())
}

#[cfg(not(feature = "whisper-cpu"))]
fn export(
    _: &Path,
    _: &Manifest,
    set: &str,
    _: NativeWeights,
    _: StepProgress<'_>,
) -> Result<(), ModelsError> {
    Err(ModelsError::Export(format!(
        "this build has no native Whisper exporter, so set `{set}` cannot be served"
    )))
}

#[cfg(test)]
mod tests {
    use super::{pack_steps, unpack_steps};

    #[test]
    fn the_steps_done_and_in_all_travel_together() {
        assert_eq!(unpack_steps(pack_steps(3, 5)), (3, 5));
        assert_eq!(unpack_steps(pack_steps(0, 0)), (0, 0));
        let most = u64::from(u32::MAX);
        assert_eq!(unpack_steps(pack_steps(u64::MAX, 7)), (most, 7));
    }
}
