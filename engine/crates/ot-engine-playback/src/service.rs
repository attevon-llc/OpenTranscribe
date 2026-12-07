//! The session table and the request paths of plan section 3.1.
//!
//! A session (`sid`, chosen by the backend) names one file, one rendition and one viewer. It is
//! `preparing` while its file's source is spooled and probed (once per file, shared by every
//! session), then `ready`. A segment request that is not cached starts or restarts the session's
//! job ([`crate::rules`]); at most `max_sessions` jobs run at once and a request that needs one
//! more is refused as busy. The [`Playback::sweep`] tick ends the jobs of idle sessions, forgets
//! sessions past their TTL, and sweeps the cache.

mod fallback;

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use sha2::{Digest as _, Sha256};
use tokio::io::AsyncReadExt as _;
use tokio::sync::{OnceCell, watch};
use tokio::time::{Instant, timeout_at};

use ot_engine_audio::ffmpeg::args::{PLAYBACK_RECIPE_VERSION, PlaybackPipeline};

use crate::backend::{BackendError, GpuLease, JobLimits, MediaBackend, Probe};
use crate::cache::{Cache, FileKey};
use crate::job::{Job, JobContext, JobEnd, RenditionFiles};
use crate::keyframes::KeyframeScan;
use crate::metrics::{NoMetrics, PlaybackMetrics, SessionPath};
use crate::pipeline::{choose, reacquire};
use crate::playlist::SegmentPlan;
use crate::rendition::{EncoderPolicy, Rendition, Route};
use crate::rules::{Action, decide};
use crate::settings::PlaybackSettings;
use crate::splitter::SplitLimits;

/// What made a request busy (the `reason` of a `playback_busy` answer).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum BusyReason {
    /// Every job slot is taken, or the table is full of sessions with running jobs.
    Sessions,
    /// The cache's file system has less free space than `cache_min_free_gib`.
    Disk,
    /// The session's pipeline needs a card lease (NVENC session or VRAM) that is not free.
    Encoder,
}

impl BusyReason {
    /// The wire and metric name.
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Sessions => "sessions",
            Self::Disk => "disk",
            Self::Encoder => "encoder",
        }
    }
}

/// Why a request was not served.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum PlaybackError {
    /// Unknown session, a segment out of range, or a failed rendition (all a 404).
    #[error("not found")]
    NotFound,
    /// Something the request needs is taken (`playback_busy`).
    #[error("playback is busy: {}", .0.as_str())]
    Busy(BusyReason),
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
    /// What to render; its pipeline is [`PlaybackPipeline::Cpu`] (the session chooses the real
    /// one, [`crate::pipeline`]).
    pub rendition: Rendition,
    /// Whether the card may be used for the video.
    pub encoder: EncoderPolicy,
    /// A pre-render (plan section 6): the whole rendition is written from segment 0, unthrottled,
    /// for the backend to copy into object storage. It is not a viewer's session.
    pub render: bool,
}

/// How far a pre-render is.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RenderStatus {
    /// The source is being spooled and probed (or scanned).
    Preparing,
    /// Prepared, but every job slot is taken: the next status call tries again.
    Waiting,
    /// Segments written so far.
    Rendering {
        /// Complete segments.
        done: u32,
        /// Segments in the playlist.
        total: u32,
    },
    /// Every segment and the init segment are in the cache.
    Done {
        /// Segments in the playlist.
        total: u32,
    },
    /// The render cannot finish.
    Failed(String),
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
struct FileState {
    /// The spooled and probed source.
    prepared: OnceCell<Probe>,
    /// The copy plan of a source whose keyframes were scanned; `None`: it cannot be copied.
    copy: OnceCell<Option<SegmentPlan>>,
    failure: Mutex<Option<PlaybackError>>,
    /// Bumped when a preparation ends, for the requests waiting on it.
    settled: watch::Sender<u64>,
    /// A job on the card failed for this file: its sessions decode and encode on the CPU from now
    /// on, instead of trying the card and failing again.
    gpu_failed: AtomicBool,
}

struct Session {
    file: FileKey,
    /// What the viewer asked for: a re-registration is compared with it.
    requested: Rendition,
    /// What is rendered: a copy request falls back to a transcode when the source cannot be
    /// copied, and a source without video renders audio only.
    rendition: Rendition,
    policy: EncoderPolicy,
    /// A pre-render: its job is unthrottled and survives idleness.
    render: bool,
    /// Whether the session has chosen its pipeline: it keeps it for its whole life, because two
    /// pipelines do not write the same init segment.
    pipeline_chosen: bool,
    /// What this session holds on the card while it has a job.
    lease: Option<GpuLease>,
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
    metrics: Arc<dyn PlaybackMetrics>,
}

impl std::fmt::Debug for Playback {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Playback")
            .field("settings", &self.settings)
            .finish_non_exhaustive()
    }
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
}

/// The rendition key: `hex(sha256(file, route, audio, height, pipeline, PLAYBACK_RECIPE_VERSION))[:16]`.
#[must_use]
pub fn rendition_key(file: &FileKey, r: &Rendition) -> String {
    let mut h = Sha256::new();
    let text = format!(
        "{}\0{}\0{}\0{}\0{}\0{PLAYBACK_RECIPE_VERSION}",
        file.as_str(),
        r.route.as_str(),
        r.audio_stream,
        r.max_height,
        r.pipeline.as_str()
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
    pub fn new(
        settings: PlaybackSettings,
        backend: Arc<dyn MediaBackend>,
    ) -> std::io::Result<Self> {
        let cache = Cache::open(
            settings.cache_dir.clone(),
            settings.cache_max_bytes,
            settings.cache_idle_ttl,
        )?;
        Ok(Self {
            settings,
            backend,
            cache: Arc::new(cache),
            table: Mutex::new(Table::default()),
            metrics: Arc::new(NoMetrics),
        })
    }

    /// The service reporting into `metrics` (none by default).
    #[must_use]
    pub fn with_metrics(mut self, metrics: Arc<dyn PlaybackMetrics>) -> Self {
        self.metrics = metrics;
        self
    }

    /// A `playback_busy` answer, counted.
    fn busy(&self, reason: BusyReason) -> PlaybackError {
        self.metrics.refused(reason);
        PlaybackError::Busy(reason)
    }

    /// The settings.
    #[must_use]
    pub fn settings(&self) -> &PlaybackSettings {
        &self.settings
    }

    /// Registers session `sid` (idempotent) and starts preparing its file.
    ///
    /// # Errors
    /// [`PlaybackError::Busy`] when the table is full of sessions with running jobs, every job
    /// slot is taken by other sessions, or the cache's disk is below its free-space floor;
    /// [`PlaybackError::NotFound`] for a `sid` of another file.
    pub fn open(
        self: &Arc<Self>,
        sid: &str,
        req: OpenRequest,
    ) -> Result<SessionState, PlaybackError> {
        let state = {
            let mut table = lock(&self.table);
            if let Some(s) = table.sessions.get_mut(sid) {
                if s.file != req.file || s.requested != req.rendition {
                    return Err(PlaybackError::NotFound);
                }
                s.last_request = Instant::now();
            } else {
                let jobs = table.sessions.values().filter(|s| s.job.is_some()).count();
                if jobs >= self.settings.max_sessions {
                    return Err(self.busy(BusyReason::Sessions));
                }
                self.check_disk()?;
                if table.sessions.len() >= self.settings.max_registered()
                    && !evict_lru_idle(&mut table, &self.cache)
                {
                    return Err(self.busy(BusyReason::Sessions));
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
                        requested: req.rendition,
                        rendition: req.rendition,
                        policy: req.encoder,
                        render: req.render,
                        pipeline_chosen: false,
                        lease: None,
                        files,
                        last_request: Instant::now(),
                        job: None,
                    },
                );
            }
            Arc::clone(table.files.entry(req.file.clone()).or_insert_with(|| {
                Arc::new(FileState {
                    prepared: OnceCell::new(),
                    copy: OnceCell::new(),
                    failure: Mutex::new(None),
                    settled: watch::Sender::new(0),
                    gpu_failed: AtomicBool::new(false),
                })
            }))
        };
        if let Some((plan, _)) = self.resolve(&state, req.rendition) {
            return Ok(SessionState::Ready {
                segment_count: plan.count(),
            });
        }
        let this = Arc::clone(self);
        // Bounded: one task per registered session at most, and it ends with the preparation.
        tokio::spawn(async move { this.prepare(&req, &state).await });
        Ok(SessionState::Preparing)
    }

    async fn prepare(&self, req: &OpenRequest, state: &FileState) {
        *lock(&state.failure) = None;
        let result = self.prepare_source(req, state).await;
        let result = match result {
            Ok(probe) if req.rendition.route == Route::Copy && probe.has_video => {
                self.prepare_copy(&req.file, state, probe).await
            }
            other => other.map(|_| ()),
        };
        *lock(&state.failure) = result.err();
        state.settled.send_modify(|g| *g += 1);
    }

    /// Spools and probes the source, once per file.
    async fn prepare_source(
        &self,
        req: &OpenRequest,
        state: &FileState,
    ) -> Result<Probe, PlaybackError> {
        state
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
                SegmentPlan::new(probe.duration_s, self.settings.segment_seconds)
                    .map_err(|e| PlaybackError::Failed(e.to_string()))?;
                Ok(probe)
            })
            .await
            .copied()
    }

    /// Scans the source's keyframes, once per file. A source that cannot be copied (its codec, a
    /// scan that fails, keyframes too far apart) is recorded as such, and the session transcodes.
    async fn prepare_copy(
        &self,
        file: &FileKey,
        state: &FileState,
        probe: Probe,
    ) -> Result<(), PlaybackError> {
        state
            .copy
            .get_or_try_init(|| async {
                let source = self.cache.source_path(file);
                match self.scan(&source, probe).await {
                    Ok(plan) => Ok::<_, PlaybackError>(plan),
                    Err(why) => {
                        tracing::info!(file = file.as_str(), %why, "playback: copying is not possible, transcoding instead");
                        Ok(None)
                    }
                }
            })
            .await
            .map(|_| ())
    }

    async fn scan(
        &self,
        source: &std::path::Path,
        probe: Probe,
    ) -> Result<Option<SegmentPlan>, String> {
        let Some(codec) = probe.video_codec.filter(|c| c.copyable()) else {
            return Ok(None);
        };
        let limits = self.job_limits(probe.duration_s);
        let wall = std::time::Duration::from_secs(u64::from(limits.cpu_seconds));
        let mut output = self
            .backend
            .scan_keyframes(source, limits)
            .await
            .map_err(|e| e.to_string())?;
        let mut scan = KeyframeScan::new(
            f64::from(self.settings.segment_seconds),
            self.settings.max_box_bytes,
        );
        let read = async {
            let mut buf = vec![0u8; 64 * 1024];
            loop {
                let n = output
                    .read(&mut buf)
                    .await
                    .map_err(|e| format!("read: {e}"))?;
                if n == 0 {
                    return Ok::<(), String>(());
                }
                scan.push(&buf[..n]).map_err(|e| e.to_string())?;
            }
        };
        tokio::time::timeout(wall, read)
            .await
            .map_err(|_| "the keyframe scan took too long".to_owned())??;
        drop(output);
        let starts = scan.finish().map_err(|e| e.to_string())?;
        let plan = SegmentPlan::from_keyframes(probe.duration_s, &starts, codec.mp4_tag())
            .map_err(|e| e.to_string())?;
        if plan.longest_s() > f64::from(self.settings.copy_max_segment_s) {
            return Err(format!(
                "keyframes are up to {:.0} s apart",
                plan.longest_s()
            ));
        }
        Ok(Some(plan))
    }

    /// Refuses new work while the cache's file system is below `cache_min_free_bytes`: segments
    /// would fail to write mid-stream. An unreadable free space counts as too little.
    fn check_disk(&self) -> Result<(), PlaybackError> {
        let floor = self.settings.cache_min_free_bytes;
        if floor == 0 {
            return Ok(());
        }
        match self.backend.free_bytes(&self.settings.cache_dir) {
            Ok(free) if free >= floor => Ok(()),
            Ok(free) => {
                tracing::warn!(
                    free,
                    floor,
                    "playback: the cache disk is below its free-space floor"
                );
                Err(self.busy(BusyReason::Disk))
            }
            Err(e) => {
                tracing::warn!(error = %e, "playback: the cache disk's free space is unknown");
                Err(self.busy(BusyReason::Disk))
            }
        }
    }

    fn job_limits(&self, remaining_s: f64) -> JobLimits {
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "a positive number of seconds, clamped to u32 by the float-to-int cast"
        )]
        let cpu = (remaining_s.max(0.0) * self.settings.cpu_rt_factor).max(120.0) as u32;
        JobLimits {
            cpu_seconds: cpu,
            address_space_mib: self.settings.address_space_mib,
            nice: self.settings.nice,
        }
    }

    /// The plan and the route a session renders, once its file is prepared (`None`: not yet).
    fn resolve(&self, state: &FileState, requested: Rendition) -> Option<(SegmentPlan, Route)> {
        let probe = state.prepared.get()?;
        let uniform = |route| {
            SegmentPlan::new(probe.duration_s, self.settings.segment_seconds)
                .ok()
                .map(|plan| (plan, route))
        };
        if !probe.has_video {
            return uniform(Route::Audio);
        }
        if requested.route != Route::Copy {
            return uniform(requested.route);
        }
        match state.copy.get()? {
            Some(plan) => Some((plan.clone(), Route::Copy)),
            None => uniform(Route::Video),
        }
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

    /// Waits for `sid`'s file to be prepared and returns the session's plan, switching the
    /// session to the route it will render when that is not the one it asked for.
    async fn ready(&self, sid: &str) -> Result<SegmentPlan, PlaybackError> {
        let (state, _) = self.file_state(sid)?;
        let deadline = Instant::now() + self.settings.manifest_wait;
        let mut settled = state.settled.subscribe();
        loop {
            let requested = lock(&self.table)
                .sessions
                .get(sid)
                .map(|s| s.requested)
                .ok_or(PlaybackError::NotFound)?;
            if let Some((plan, route, probe)) = self.resolve_probed(&state, requested) {
                self.adopt(sid, route, &probe)?;
                return Ok(plan);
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

    /// [`Playback::resolve`] with the probe it resolved from.
    fn resolve_probed(
        &self,
        state: &FileState,
        requested: Rendition,
    ) -> Option<(SegmentPlan, Route, Probe)> {
        let (plan, route) = self.resolve(state, requested)?;
        Some((plan, route, *state.prepared.get()?))
    }

    /// Makes `route` the one `sid` renders, with the pipeline it keeps for its whole life
    /// ([`crate::pipeline::choose`]); its files are those of that rendition.
    fn adopt(&self, sid: &str, route: Route, probe: &Probe) -> Result<(), PlaybackError> {
        let mut table = lock(&self.table);
        let (file, mut rendition, policy) = {
            let s = table.sessions.get(sid).ok_or(PlaybackError::NotFound)?;
            if s.rendition.route == route && (s.pipeline_chosen || route != Route::Video) {
                return Ok(());
            }
            let gpu_failed = table
                .files
                .get(&s.file)
                .is_some_and(|f| f.gpu_failed.load(Ordering::Relaxed));
            let policy = if gpu_failed {
                EncoderPolicy::Cpu
            } else {
                s.policy
            };
            (s.file.clone(), s.rendition, policy)
        };
        rendition.route = route;
        rendition.pipeline = PlaybackPipeline::Cpu;
        let mut lease = None;
        let mut path = match route {
            Route::Copy => SessionPath::Copy,
            Route::Video | Route::Audio => SessionPath::Cpu,
        };
        if route == Route::Video {
            let choice = choose(policy, probe, self.backend.gpu());
            tracing::info!(
                pipeline = choice.pipeline.as_str(),
                fallback = choice.fallback.map(|f| f.as_str()),
                "playback: video pipeline chosen"
            );
            if let Some(reason) = choice.fallback {
                self.metrics.gpu_fallback(reason);
            }
            if choice.pipeline.uses_gpu() {
                path = SessionPath::Gpu;
            }
            rendition.pipeline = choice.pipeline;
            lease = choice.lease;
        }
        self.metrics.session(path);
        let dir = self
            .cache
            .rendition_dir(&file, &rendition_key(&file, &rendition));
        let files = shared_files(&table, &file, &dir)
            .unwrap_or_else(|| Arc::new(RenditionFiles::new(file, dir)));
        let s = table.sessions.get_mut(sid).ok_or(PlaybackError::NotFound)?;
        s.rendition = rendition;
        s.pipeline_chosen = true;
        s.lease = lease;
        s.files = files;
        Ok(())
    }

    /// The playlist of `sid`, waiting up to `manifest_wait` for the session to be ready.
    ///
    /// # Errors
    /// [`PlaybackError`].
    pub async fn playlist(&self, sid: &str) -> Result<String, PlaybackError> {
        Ok(self.ready(sid).await?.render())
    }

    /// The init segment of `sid`'s rendition.
    ///
    /// # Errors
    /// [`PlaybackError`].
    pub async fn init(&self, sid: &str) -> Result<PathBuf, PlaybackError> {
        let plan = self.ready(sid).await?;
        let path = self.files_of(sid)?.init_path();
        if path_exists(&path).await {
            return Ok(path);
        }
        self.produce(sid, 0, &plan, |files, _| files.init_path())
            .await
    }

    /// Segment `n` of `sid`, starting or restarting its job when it is not cached.
    ///
    /// # Errors
    /// [`PlaybackError`].
    pub async fn segment(&self, sid: &str, n: u32) -> Result<PathBuf, PlaybackError> {
        let plan = self.ready(sid).await?;
        if n >= plan.count() {
            return Err(PlaybackError::NotFound);
        }
        let path = self.files_of(sid)?.segment_path(n);
        let cached = path_exists(&path).await;
        self.metrics.cache_request(cached);
        if cached {
            if let Some(job) = lock(&self.table)
                .sessions
                .get(sid)
                .and_then(|s| s.job.as_ref())
            {
                job.demand(n);
            }
            return Ok(path);
        }
        self.produce(sid, n, &plan, |files, n| files.segment_path(n))
            .await
    }

    fn files_of(&self, sid: &str) -> Result<Arc<RenditionFiles>, PlaybackError> {
        let table = lock(&self.table);
        let s = table.sessions.get(sid).ok_or(PlaybackError::NotFound)?;
        Ok(Arc::clone(&s.files))
    }

    async fn ensure_job(&self, sid: &str, n: u32, plan: SegmentPlan) -> Result<(), PlaybackError> {
        let (rendition, files, file, render) = {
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
                return Err(self.busy(BusyReason::Sessions));
            }
            self.check_disk()?;
            // The session's pipeline is fixed (it wrote the cached init), so a session that
            // gave its lease back while idle waits for one instead of switching.
            if s.lease.is_none() {
                s.lease = reacquire(s.rendition.pipeline, self.backend.gpu())
                    .map_err(|_| self.busy(BusyReason::Encoder))?;
            }
            // End the old child before the new one starts.
            if s.job.take().is_some() {
                self.metrics.restart();
            }
            (s.rendition, Arc::clone(&s.files), s.file.clone(), s.render)
        };
        let spec = rendition.job(&plan, n, self.settings.threads_per_session);
        let mut limits = self.job_limits((plan.duration_s() - plan.start_s(n)).max(0.0));
        if rendition.pipeline.uses_gpu() {
            // The CUDA driver reserves more address space than a CPU child may map.
            limits.address_space_mib = self.settings.gpu_address_space_mib;
        }
        let source = self.cache.source_path(&file);
        let output = self
            .backend
            .start(&source, &spec, limits)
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
            // A pre-render writes everything at once; a viewer's job stays ahead of its player.
            ahead_segments: if render {
                u32::MAX
            } else {
                self.settings.ahead_segments
            },
            metrics: Arc::clone(&self.metrics),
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
                // The job may have written this very segment and ended since the check above.
                Some(JobEnd::Complete) if path_exists(path).await => return Ok(path.to_owned()),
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

    /// How far the pre-render `sid` is, starting its job when the file is prepared and a slot is
    /// free (so the caller's polling is what drives it, and a full house is `Waiting`, not an
    /// error). Counts as a request: a polled render is never forgotten.
    ///
    /// # Errors
    /// [`PlaybackError::NotFound`] for a session that is not a pre-render.
    pub async fn render_status(&self, sid: &str) -> Result<RenderStatus, PlaybackError> {
        let (state, _) = self.file_state(sid)?;
        let (requested, is_render) = {
            let table = lock(&self.table);
            let s = table.sessions.get(sid).ok_or(PlaybackError::NotFound)?;
            (s.requested, s.render)
        };
        if !is_render {
            return Err(PlaybackError::NotFound);
        }
        let Some((plan, route, probe)) = self.resolve_probed(&state, requested) else {
            return Ok(match lock(&state.failure).clone() {
                Some(e) => RenderStatus::Failed(e.to_string()),
                None => RenderStatus::Preparing,
            });
        };
        self.adopt(sid, route, &probe)?;
        let mut progress = lock(&self.table)
            .sessions
            .get(sid)
            .and_then(|s| s.job.as_ref().map(Job::progress));
        if let Some(JobEnd::Failed(why)) = progress.as_ref().and_then(|p| p.ended.as_ref())
            && let Some(old) = self.fall_back(sid, why)
        {
            self.discard(&old).await;
            progress = None;
        }
        match progress {
            None => {
                let mut started = self.ensure_job(sid, 0, plan.clone()).await;
                if let Err(PlaybackError::Failed(why)) = &started
                    && let Some(old) = self.fall_back(sid, why)
                {
                    self.discard(&old).await;
                    started = self.ensure_job(sid, 0, plan.clone()).await;
                }
                match started {
                    Ok(()) => Ok(RenderStatus::Rendering {
                        done: 0,
                        total: plan.count(),
                    }),
                    Err(PlaybackError::Busy(_)) => Ok(RenderStatus::Waiting),
                    Err(e) => Ok(RenderStatus::Failed(e.to_string())),
                }
            }
            Some(p) => Ok(match p.ended {
                None => RenderStatus::Rendering {
                    done: p.next,
                    total: plan.count(),
                },
                Some(JobEnd::Complete) => RenderStatus::Done {
                    total: plan.count(),
                },
                Some(JobEnd::Failed(why)) => RenderStatus::Failed(why),
            }),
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
                if idle >= self.settings.session_idle && !s.render {
                    s.job = None;
                    s.lease = None;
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
        let evicted = self.cache.sweep().await?;
        self.metrics
            .evicted(u64::try_from(evicted.len()).unwrap_or(u64::MAX));
        Ok(())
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

/// Forgets the least recently used session without a job; `false` when every one has a job.
fn evict_lru_idle(table: &mut Table, cache: &Cache) -> bool {
    let Some(victim) = table
        .sessions
        .iter()
        .filter(|(_, s)| s.job.is_none())
        .min_by_key(|(_, s)| s.last_request)
        .map(|(sid, _)| sid.clone())
    else {
        return false;
    };
    if let Some(s) = table.sessions.remove(&victim) {
        cache.unpin(&s.file);
    }
    true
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
