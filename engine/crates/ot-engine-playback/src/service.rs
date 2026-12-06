//! The session table and the request paths of plan section 3.1.
//!
//! A session (`sid`, chosen by the backend) names one file, one rendition and one viewer. It is
//! `preparing` while its file's source is spooled and probed (once per file, shared by every
//! session), then `ready`. A segment request that is not cached starts or restarts the session's
//! job ([`crate::rules`]); at most `max_sessions` jobs run at once and a request that needs one
//! more is refused as busy. The [`Playback::sweep`] tick ends the jobs of idle sessions, forgets
//! sessions past their TTL, and sweeps the cache.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use sha2::{Digest as _, Sha256};
use tokio::sync::{OnceCell, watch};
use tokio::time::{Instant, timeout_at};

use crate::argv::{PIPELINE_VERSION, Rendition, Route, job_args};
use crate::backend::{BackendError, JobLimits, MediaBackend, Probe};
use crate::cache::{Cache, FileKey};
use crate::job::{Job, JobContext, JobEnd, RenditionFiles};
use crate::playlist::SegmentPlan;
use crate::rules::{Action, decide};
use crate::settings::PlaybackSettings;
use crate::splitter::SplitLimits;

/// Why a request was not served.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum PlaybackError {
    /// Unknown session, a segment out of range, or a failed rendition (all a 404).
    #[error("not found")]
    NotFound,
    /// Every job slot is taken (`playback_busy`).
    #[error("playback is busy")]
    Busy,
    /// Not ready within the wait (`Retry-After`).
    #[error("not ready yet")]
    NotReady,
    /// The source is over the cache's limit (`playback_too_large`).
    #[error("the source is too large to play back")]
    TooLarge,
    /// The source could not be fetched or opened.
    #[error("{0}")]
    Failed(String),
}

/// A session request (`PUT /v1/playback/sessions/{sid}`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OpenRequest {
    /// The file.
    pub file: FileKey,
    /// A presigned URL of the original.
    pub source_url: String,
    /// What to render.
    pub rendition: Rendition,
}

/// A session's state.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SessionState {
    /// The source is being spooled and probed.
    Preparing,
    /// The playlist can be served.
    Ready {
        /// Segments in the playlist.
        segment_count: u32,
    },
}

/// Counts for `/v1/playback/status`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Status {
    /// Registered sessions.
    pub sessions: usize,
    /// Running jobs.
    pub jobs: usize,
    /// Bytes in the cache.
    pub cache_bytes: u64,
}

#[derive(Debug)]
struct Prepared {
    plan: SegmentPlan,
    probe: Probe,
}

#[derive(Debug)]
struct FileState {
    prepared: OnceCell<Prepared>,
    failure: Mutex<Option<PlaybackError>>,
    /// Bumped when a preparation ends, for the requests waiting on it.
    settled: watch::Sender<u64>,
}

struct Session {
    file: FileKey,
    rendition: Rendition,
    files: Arc<RenditionFiles>,
    last_request: Instant,
    job: Option<Job>,
}

#[derive(Default)]
struct Table {
    sessions: HashMap<String, Session>,
    files: HashMap<FileKey, Arc<FileState>>,
}

/// The playback service.
pub struct Playback {
    settings: PlaybackSettings,
    backend: Arc<dyn MediaBackend>,
    cache: Arc<Cache>,
    table: Mutex<Table>,
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
}

/// The rendition key: `hex(sha256(file, route, audio, height, encoder, PIPELINE_VERSION))[:16]`.
#[must_use]
pub fn rendition_key(file: &FileKey, r: &Rendition) -> String {
    let mut h = Sha256::new();
    let text = format!(
        "{}\0{}\0{}\0{}\0cpu\0{PIPELINE_VERSION}",
        file.as_str(),
        r.route.as_str(),
        r.audio_stream,
        r.max_height
    );
    h.update(text.as_bytes());
    h.finalize()
        .iter()
        .take(8)
        .map(|b| format!("{b:02x}"))
        .collect()
}

impl Playback {
    /// The service over a freshly wiped cache.
    ///
    /// # Errors
    /// The I/O error of the cache wipe.
    pub async fn new(
        settings: PlaybackSettings,
        backend: Arc<dyn MediaBackend>,
    ) -> std::io::Result<Self> {
        let cache = Cache::open(
            settings.cache_dir.clone(),
            settings.cache_max_bytes,
            settings.cache_idle_ttl,
        )
        .await?;
        Ok(Self {
            settings,
            backend,
            cache: Arc::new(cache),
            table: Mutex::new(Table::default()),
        })
    }

    /// The settings.
    #[must_use]
    pub fn settings(&self) -> &PlaybackSettings {
        &self.settings
    }

    /// Registers session `sid` (idempotent) and starts preparing its file.
    ///
    /// # Errors
    /// [`PlaybackError::Busy`] when the table is full of sessions with running jobs, or every job
    /// slot is taken by other sessions; [`PlaybackError::NotFound`] for a `sid` of another file.
    pub fn open(
        self: &Arc<Self>,
        sid: &str,
        req: OpenRequest,
    ) -> Result<SessionState, PlaybackError> {
        let state = {
            let mut table = lock(&self.table);
            if let Some(s) = table.sessions.get_mut(sid) {
                if s.file != req.file || s.rendition != req.rendition {
                    return Err(PlaybackError::NotFound);
                }
                s.last_request = Instant::now();
            } else {
                let jobs = table.sessions.values().filter(|s| s.job.is_some()).count();
                if jobs >= self.settings.max_sessions {
                    return Err(PlaybackError::Busy);
                }
                if table.sessions.len() >= self.settings.max_registered() {
                    evict_lru_idle(&mut table, &self.cache)?;
                }
                let rkey = rendition_key(&req.file, &req.rendition);
                let dir = self.cache.rendition_dir(&req.file, &rkey);
                let files = shared_files(&table, &req.file, &dir)
                    .unwrap_or_else(|| Arc::new(RenditionFiles::new(req.file.clone(), dir)));
                self.cache.pin(&req.file);
                table.sessions.insert(
                    sid.to_owned(),
                    Session {
                        file: req.file.clone(),
                        rendition: req.rendition,
                        files,
                        last_request: Instant::now(),
                        job: None,
                    },
                );
            }
            Arc::clone(table.files.entry(req.file.clone()).or_insert_with(|| {
                Arc::new(FileState {
                    prepared: OnceCell::new(),
                    failure: Mutex::new(None),
                    settled: watch::Sender::new(0),
                })
            }))
        };
        if let Some(p) = state.prepared.get() {
            return Ok(SessionState::Ready {
                segment_count: p.plan.count(),
            });
        }
        let this = Arc::clone(self);
        // Bounded: one task per registered session at most, and it ends with the preparation.
        tokio::spawn(async move { this.prepare(&req, &state).await });
        Ok(SessionState::Preparing)
    }

    async fn prepare(&self, req: &OpenRequest, state: &FileState) {
        *lock(&state.failure) = None;
        let result = state
            .prepared
            .get_or_try_init(|| async {
                let source = self.cache.source_path(&req.file);
                if let Some(dir) = source.parent() {
                    tokio::fs::create_dir_all(dir)
                        .await
                        .map_err(|e| PlaybackError::Failed(format!("cache: {e}")))?;
                }
                let max = self.settings.source_max_bytes.min(self.cache.max_bytes());
                let fetched = self.backend.fetch(&req.source_url, &source, max).await;
                let bytes = match fetched {
                    Ok(b) => b,
                    Err(e) => {
                        let _ = tokio::fs::remove_file(&source).await;
                        return Err(backend_error(e));
                    }
                };
                self.cache.add_bytes(&req.file, bytes);
                let probe = self.backend.probe(&source).await.map_err(backend_error)?;
                let plan = SegmentPlan::new(probe.duration_s, self.settings.segment_seconds)
                    .map_err(|e| PlaybackError::Failed(e.to_string()))?;
                Ok(Prepared { plan, probe })
            })
            .await;
        *lock(&state.failure) = result.err();
        state.settled.send_modify(|g| *g += 1);
    }

    fn file_state(&self, sid: &str) -> Result<(Arc<FileState>, FileKey), PlaybackError> {
        let mut table = lock(&self.table);
        let session = table.sessions.get_mut(sid).ok_or(PlaybackError::NotFound)?;
        session.last_request = Instant::now();
        let file = session.file.clone();
        self.cache.touch(&file);
        let state = table.files.get(&file).ok_or(PlaybackError::NotFound)?;
        Ok((Arc::clone(state), file))
    }

    async fn ready(
        &self,
        sid: &str,
    ) -> Result<(Arc<FileState>, SegmentPlan, Probe), PlaybackError> {
        let (state, _) = self.file_state(sid)?;
        let deadline = Instant::now() + self.settings.manifest_wait;
        let mut settled = state.settled.subscribe();
        loop {
            if let Some(p) = state.prepared.get() {
                return Ok((Arc::clone(&state), p.plan, p.probe));
            }
            if let Some(e) = lock(&state.failure).clone() {
                return Err(e);
            }
            match timeout_at(deadline, settled.changed()).await {
                Ok(Ok(())) => {}
                Ok(Err(_)) => return Err(PlaybackError::NotFound),
                Err(_) => return Err(PlaybackError::NotReady),
            }
        }
    }

    /// The playlist of `sid`, waiting up to `manifest_wait` for the session to be ready.
    ///
    /// # Errors
    /// [`PlaybackError`].
    pub async fn playlist(&self, sid: &str) -> Result<String, PlaybackError> {
        let (_, plan, _) = self.ready(sid).await?;
        Ok(plan.render())
    }

    /// The init segment of `sid`'s rendition.
    ///
    /// # Errors
    /// [`PlaybackError`].
    pub async fn init(&self, sid: &str) -> Result<PathBuf, PlaybackError> {
        let (_, plan, probe) = self.ready(sid).await?;
        let files = self.files_of(sid)?;
        let path = files.init_path();
        if !path_exists(&path).await {
            self.ensure_job(sid, 0, plan, probe).await?;
        }
        self.wait_for(sid, &files, &path).await
    }

    /// Segment `n` of `sid`, starting or restarting its job when it is not cached.
    ///
    /// # Errors
    /// [`PlaybackError`].
    pub async fn segment(&self, sid: &str, n: u32) -> Result<PathBuf, PlaybackError> {
        let (_, plan, probe) = self.ready(sid).await?;
        if n >= plan.count() {
            return Err(PlaybackError::NotFound);
        }
        let files = self.files_of(sid)?;
        let path = files.segment_path(n);
        if path_exists(&path).await {
            if let Some(job) = lock(&self.table)
                .sessions
                .get(sid)
                .and_then(|s| s.job.as_ref())
            {
                job.demand(n);
            }
            return Ok(path);
        }
        self.ensure_job(sid, n, plan, probe).await?;
        self.wait_for(sid, &files, &path).await
    }

    fn files_of(&self, sid: &str) -> Result<Arc<RenditionFiles>, PlaybackError> {
        let table = lock(&self.table);
        let s = table.sessions.get(sid).ok_or(PlaybackError::NotFound)?;
        Ok(Arc::clone(&s.files))
    }

    async fn ensure_job(
        &self,
        sid: &str,
        n: u32,
        plan: SegmentPlan,
        probe: Probe,
    ) -> Result<(), PlaybackError> {
        let (rendition, files, file) = {
            let mut table = lock(&self.table);
            let running = table.sessions.values().filter(|s| s.job.is_some()).count();
            let s = table.sessions.get_mut(sid).ok_or(PlaybackError::NotFound)?;
            let next = s
                .job
                .as_ref()
                .map(Job::progress)
                .filter(|p| p.ended.is_none())
                .map(|p| p.next);
            if decide(next, n, self.settings.restart_gap_segments) == Action::Wait {
                if let Some(job) = &s.job {
                    job.demand(n);
                }
                return Ok(());
            }
            if s.job.is_none() && running >= self.settings.max_sessions {
                return Err(PlaybackError::Busy);
            }
            // End the old child before the new one starts.
            s.job = None;
            (s.rendition, Arc::clone(&s.files), s.file.clone())
        };
        let mut rendition = rendition;
        if !probe.has_video {
            rendition.route = Route::HlsAudio;
        }
        let args = job_args(
            &rendition,
            n,
            plan.segment_seconds(),
            self.settings.threads_per_session,
        );
        let remaining = (plan.duration_s() - plan.start_s(n)).max(0.0);
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "a positive number of seconds, clamped to u32 by the float-to-int cast"
        )]
        let cpu = (remaining * self.settings.cpu_rt_factor).max(120.0) as u32;
        let limits = JobLimits {
            cpu_seconds: cpu,
            address_space_mib: self.settings.address_space_mib,
        };
        let source = self.cache.source_path(&file);
        let output = self
            .backend
            .start(&source, &args, limits)
            .await
            .map_err(backend_error)?;
        let ctx = JobContext {
            cache: Arc::clone(&self.cache),
            files,
            plan,
            limits: SplitLimits {
                max_box_bytes: self.settings.max_box_bytes,
                max_segment_bytes: self.settings.max_segment_bytes,
            },
            ahead_segments: self.settings.ahead_segments,
        };
        let job = Job::spawn(ctx, output, n);
        if let Some(s) = lock(&self.table).sessions.get_mut(sid) {
            s.job = Some(job);
        }
        Ok(())
    }

    async fn wait_for(
        &self,
        sid: &str,
        files: &RenditionFiles,
        path: &std::path::Path,
    ) -> Result<PathBuf, PlaybackError> {
        let deadline = Instant::now() + self.settings.segment_wait;
        let mut written = files.written.subscribe();
        loop {
            if path_exists(path).await {
                return Ok(path.to_owned());
            }
            let ended = lock(&self.table)
                .sessions
                .get(sid)
                .and_then(|s| s.job.as_ref().map(|j| j.progress().ended))
                .ok_or(PlaybackError::NotFound)?;
            match ended {
                Some(JobEnd::Failed(e)) => return Err(PlaybackError::Failed(e)),
                Some(JobEnd::Complete) => return Err(PlaybackError::NotFound),
                None => {}
            }
            match timeout_at(deadline, written.changed()).await {
                Ok(Ok(())) => {}
                Ok(Err(_)) => return Err(PlaybackError::NotFound),
                Err(_) => return Err(PlaybackError::NotReady),
            }
        }
    }

    /// Ends `sid`'s job and forgets it; the cache stays.
    pub fn close(&self, sid: &str) {
        let removed = lock(&self.table).sessions.remove(sid);
        if let Some(s) = removed {
            self.cache.unpin(&s.file);
        }
    }

    /// Ends every session of `file` and deletes its cache directory.
    ///
    /// # Errors
    /// The I/O error of the removal.
    pub async fn purge(&self, file: &FileKey) -> std::io::Result<()> {
        {
            let mut table = lock(&self.table);
            table.sessions.retain(|_, s| &s.file != file);
            table.files.remove(file);
        }
        self.cache.purge(file).await
    }

    /// Ends the jobs of sessions idle for `session_idle`, forgets those idle for `session_ttl`,
    /// then sweeps the cache. Run every `sweep_interval`.
    ///
    /// # Errors
    /// The I/O error of a cache removal.
    pub async fn sweep(&self) -> std::io::Result<()> {
        let now = Instant::now();
        {
            let mut table = lock(&self.table);
            let mut forgotten = Vec::new();
            table.sessions.retain(|_, s| {
                let idle = now.saturating_duration_since(s.last_request);
                if idle >= self.settings.session_idle {
                    s.job = None;
                }
                let keep = idle < self.settings.session_ttl;
                if !keep {
                    forgotten.push(s.file.clone());
                }
                keep
            });
            for file in forgotten {
                self.cache.unpin(&file);
            }
            let live: std::collections::HashSet<FileKey> =
                table.sessions.values().map(|s| s.file.clone()).collect();
            table.files.retain(|f, _| live.contains(f));
        }
        self.cache.sweep().await.map(|_| ())
    }

    /// Runs [`Playback::sweep`] every `sweep_interval` until `stop` resolves.
    pub async fn run_sweeper(self: Arc<Self>, stop: impl Future<Output = ()>) {
        let mut tick = tokio::time::interval(self.settings.sweep_interval);
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        tokio::pin!(stop);
        loop {
            tokio::select! {
                () = &mut stop => return,
                _ = tick.tick() => {
                    if let Err(e) = self.sweep().await {
                        tracing::error!(error = %e, "playback cache sweep failed");
                    }
                }
            }
        }
    }

    /// Counts for the status route.
    #[must_use]
    pub fn status(&self) -> Status {
        let table = lock(&self.table);
        Status {
            sessions: table.sessions.len(),
            jobs: table.sessions.values().filter(|s| s.job.is_some()).count(),
            cache_bytes: self.cache.bytes(),
        }
    }
}

fn shared_files(table: &Table, file: &FileKey, dir: &PathBuf) -> Option<Arc<RenditionFiles>> {
    table
        .sessions
        .values()
        .find(|s| &s.file == file && &s.files.dir == dir)
        .map(|s| Arc::clone(&s.files))
}

fn evict_lru_idle(table: &mut Table, cache: &Cache) -> Result<(), PlaybackError> {
    let victim = table
        .sessions
        .iter()
        .filter(|(_, s)| s.job.is_none())
        .min_by_key(|(_, s)| s.last_request)
        .map(|(sid, _)| sid.clone())
        .ok_or(PlaybackError::Busy)?;
    if let Some(s) = table.sessions.remove(&victim) {
        cache.unpin(&s.file);
    }
    Ok(())
}

fn backend_error(e: BackendError) -> PlaybackError {
    match e {
        BackendError::TooLarge => PlaybackError::TooLarge,
        other => PlaybackError::Failed(other.to_string()),
    }
}

async fn path_exists(path: &std::path::Path) -> bool {
    tokio::fs::try_exists(path).await.unwrap_or(false)
}
