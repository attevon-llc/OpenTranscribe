//! One running job: a media child's stdout, cut into segments, written to the cache, throttled
//! by backpressure (plan sections 3.3 and 3.4).
//!
//! The job reads stdout only while the segment it is filling is fewer than `ahead_segments`
//! past the last one requested. When it stops reading, the pipe fills, ffmpeg blocks in `write`
//! and uses no CPU: Jellyfin's `TranscodingThrottler` without pause keys or signals. Dropping the
//! [`Job`] aborts its task, which drops the child's stdout, which ends the child.

use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use mp4_atom::Stsd;
use tokio::io::AsyncReadExt as _;
use tokio::sync::watch;
use tokio::task::JoinHandle;

use crate::backend::ChildOutput;
use crate::cache::{Cache, FileKey};
use crate::metrics::PlaybackMetrics;
use crate::playlist::SegmentPlan;
use crate::splitter::{Piece, SplitError, SplitLimits, Splitter};

/// Size of one read from the child.
const READ_CHUNK: usize = 64 * 1024;

/// How a job ended.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum JobEnd {
    /// The child wrote its whole stream and every segment is in the cache.
    Complete,
    /// The stream could not be cut, or did not match the stored init.
    Failed(String),
}

/// What waiters see of a job.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Progress {
    /// The segment being filled (the next one to complete).
    pub next: u32,
    /// Set once the job has ended.
    pub ended: Option<JobEnd>,
}

/// Where one rendition's files go, and the init its jobs must match.
#[derive(Debug)]
pub struct RenditionFiles {
    /// The file the rendition belongs to.
    pub file: FileKey,
    /// `<cache>/<file>/<rkey>`.
    pub dir: PathBuf,
    /// The sample descriptions of the stored init, once one is stored.
    pub init: Mutex<Option<Vec<Stsd>>>,
    /// Bumped on every file written, for waiters on any segment of the rendition.
    pub written: watch::Sender<u64>,
}

impl RenditionFiles {
    /// The rendition's files under `dir`.
    #[must_use]
    pub fn new(file: FileKey, dir: PathBuf) -> Self {
        Self {
            file,
            dir,
            init: Mutex::new(None),
            written: watch::Sender::new(0),
        }
    }

    /// `init.mp4`.
    #[must_use]
    pub fn init_path(&self) -> PathBuf {
        self.dir.join("init.mp4")
    }

    /// `seg-<n>.m4s`.
    #[must_use]
    pub fn segment_path(&self, n: u32) -> PathBuf {
        self.dir.join(format!("seg-{n}.m4s"))
    }
}

/// What a job needs besides the child.
#[derive(Debug, Clone)]
pub struct JobContext {
    /// The cache.
    pub cache: Arc<Cache>,
    /// The rendition it fills.
    pub files: Arc<RenditionFiles>,
    /// The segment plan.
    pub plan: SegmentPlan,
    /// Splitter bounds.
    pub limits: SplitLimits,
    /// Throttle distance, segments.
    pub ahead_segments: u32,
    /// Where an init mismatch is counted.
    pub metrics: Arc<dyn PlaybackMetrics>,
}

/// A running job. Dropping it ends the child.
#[derive(Debug)]
pub struct Job {
    start: u32,
    progress: watch::Receiver<Progress>,
    demand: watch::Sender<u32>,
    task: JoinHandle<()>,
}

impl Drop for Job {
    fn drop(&mut self) {
        self.task.abort();
    }
}

impl Job {
    /// Starts reading `output`, the stream of a child started at segment `start`.
    #[must_use]
    pub fn spawn(ctx: JobContext, output: ChildOutput, start: u32) -> Self {
        let (progress_tx, progress) = watch::channel(Progress {
            next: start,
            ended: None,
        });
        let (demand, demand_rx) = watch::channel(start);
        let task = tokio::spawn(async move {
            let end = run(&ctx, output, start, demand_rx, &progress_tx).await;
            let end = match end {
                Ok(()) => JobEnd::Complete,
                Err(e) => {
                    tracing::warn!(error = %e, file = ctx.files.file.as_str(), "playback job failed");
                    JobEnd::Failed(e)
                }
            };
            progress_tx.send_modify(|p| p.ended = Some(end));
            ctx.files.written.send_modify(|g| *g += 1);
        });
        Self {
            start,
            progress,
            demand,
            task,
        }
    }

    /// The segment it started at.
    #[must_use]
    pub fn start(&self) -> u32 {
        self.start
    }

    /// Its progress.
    #[must_use]
    pub fn progress(&self) -> Progress {
        self.progress.borrow().clone()
    }

    /// A receiver of its progress.
    #[must_use]
    pub fn watch(&self) -> watch::Receiver<Progress> {
        self.progress.clone()
    }

    /// Records a request for segment `n`: the job may read up to `n + ahead_segments`.
    pub fn demand(&self, n: u32) {
        self.demand.send_if_modified(|d| {
            let changed = *d != n;
            *d = n;
            changed
        });
    }
}

async fn run(
    ctx: &JobContext,
    mut output: ChildOutput,
    start: u32,
    mut demand: watch::Receiver<u32>,
    progress: &watch::Sender<Progress>,
) -> Result<(), String> {
    let mut splitter = Splitter::new(ctx.plan.clone(), ctx.limits, start);
    let mut buf = vec![0u8; READ_CHUNK];
    loop {
        let filling = splitter.current_segment().unwrap_or(start);
        // Backpressure: stop reading while far enough ahead of the viewer.
        if demand
            .wait_for(|d| filling.saturating_sub(*d) < ctx.ahead_segments)
            .await
            .is_err()
        {
            return Ok(()); // the Job was dropped
        }
        let n = output
            .read(&mut buf)
            .await
            .map_err(|e| format!("read: {e}"))?;
        if n == 0 {
            break;
        }
        let pieces = splitter.push(&buf[..n]).map_err(|e| e.to_string())?;
        store(ctx, pieces, progress).await?;
    }
    let last = splitter.finish().map_err(|e: SplitError| e.to_string())?;
    store(ctx, last.into_iter().collect(), progress).await
}

async fn store(
    ctx: &JobContext,
    pieces: Vec<Piece>,
    progress: &watch::Sender<Progress>,
) -> Result<(), String> {
    for piece in pieces {
        let written = match piece {
            Piece::Init(init) => {
                let stored = ctx.files.init.lock().map(|g| g.clone()).unwrap_or_default();
                match stored {
                    Some(stsd) if stsd != init.sample_descriptions => {
                        ctx.metrics.init_mismatch();
                        return Err("the restarted job's init does not match the stored one".into());
                    }
                    Some(_) => false,
                    None => {
                        let path = ctx.files.init_path();
                        let wrote = ctx
                            .cache
                            .write_atomic(&ctx.files.file, &path, &init.bytes)
                            .await
                            .map_err(|e| format!("write init: {e}"))?;
                        if let Ok(mut g) = ctx.files.init.lock() {
                            *g = Some(init.sample_descriptions);
                        }
                        wrote
                    }
                }
            }
            Piece::Segment { n, bytes } => {
                let path = ctx.files.segment_path(n);
                let wrote = ctx
                    .cache
                    .write_atomic(&ctx.files.file, &path, &bytes)
                    .await
                    .map_err(|e| format!("write segment {n}: {e}"))?;
                progress.send_modify(|p| p.next = p.next.max(n + 1));
                wrote
            }
        };
        if written {
            ctx.files.written.send_modify(|g| *g += 1);
        }
    }
    Ok(())
}
