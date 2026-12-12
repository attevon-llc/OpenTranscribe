//! A job opened while the VAD scan still plans it ([`AsrBackend::open`]): its windows go to the
//! feed as the planner hands them out, so the lane decodes the first windows while the scan
//! runs. Each window decodes as it would in one submission of them all (its audio, the job's
//! prompt and search, its own duration); its words wait on the delivery thread, timed, until the
//! seal places the file (`layout`, `deliver`).
//!
//! The seal places the file before the last windows enter the feed, so the job's last window
//! reaches the delivery thread after the seal and brings out every window held before it. The
//! planner of this backend (`WhisperPlanner`) always hands the last window out with the push
//! that sees the complete scan, which is what the seal carries; a seal with no window after
//! windows were added would leave them held, so it is refused.
//!
//! [`AsrBackend::open`]: crate::backend::AsrBackend::open

use std::sync::{Arc, PoisonError};

use ot_engine_core::JobCtx;

use super::exec::{JobPlan, WindowAudio, Work};
use super::feed::Feed;
use super::layout::Layout;
use super::{NativeWhisper, audio_len_s};
use crate::PcmRead;
use crate::backend::{OpenJob, WindowSink};
use crate::error::AsrError;
use crate::options::AsrOptions;
use crate::types::WindowSpec;

/// [`AsrBackend::open`] for `whisper`: `None` for a live update or a job with the hallucination
/// rule, which are submitted whole.
pub(super) fn open(
    whisper: &NativeWhisper,
    ctx: &JobCtx,
    pcm: Arc<dyn PcmRead>,
    opts: &AsrOptions,
    sink: WindowSink,
) -> Result<Option<Box<dyn OpenJob>>, AsrError> {
    if opts.alignatt.is_some() || opts.hallucination_silence_threshold.is_some() {
        return Ok(None);
    }
    whisper.check(ctx, opts)?;
    if whisper
        .runner
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .is_none()
    {
        return Err(AsrError::Backend(
            "the native Whisper runner is stopped".into(),
        ));
    }
    let job = whisper.plan_job(ctx, opts, (sink, Some(Arc::clone(&pcm))), Layout::default())?;
    Ok(Some(Box::new(NativeOpenJob::new(
        job,
        Arc::clone(&whisper.feed),
        pcm,
    ))))
}

/// The open job's handle: dropping it unsealed cancels the job's windows (its token is a child
/// of the job context's, so only this job's windows stop).
pub(super) struct NativeOpenJob {
    job: Arc<JobPlan>,
    feed: Arc<Feed>,
    source: Arc<dyn PcmRead>,
    next: u32,
    sealed: bool,
}

impl NativeOpenJob {
    pub(super) fn new(job: Arc<JobPlan>, feed: Arc<Feed>, source: Arc<dyn PcmRead>) -> Self {
        Self {
            job,
            feed,
            source,
            next: 0,
            sealed: false,
        }
    }

    /// Checks that `windows` are the next ones, in order.
    fn in_order(&self, windows: &[WindowSpec]) -> Result<(), AsrError> {
        if windows
            .iter()
            .zip(self.next..)
            .all(|(w, want)| w.index == want)
        {
            return Ok(());
        }
        Err(AsrError::Unsupported(format!(
            "an open job's windows come in index order: expected window {}",
            self.next
        )))
    }

    /// Queues `windows`, already in the layout, in the feed.
    fn queue(&mut self, windows: &[WindowSpec]) {
        let work = windows
            .iter()
            .map(|w| Work::Window {
                job: Arc::clone(&self.job),
                index: w.index,
                audio: WindowAudio::Spans(w.spans.clone()),
            })
            .collect();
        self.next += u32::try_from(windows.len()).unwrap_or(u32::MAX);
        self.feed.submit(&self.job, work);
    }
}

impl OpenJob for NativeOpenJob {
    fn add(&mut self, windows: Vec<WindowSpec>) -> Result<(), AsrError> {
        if self.job.cancel.is_cancelled() {
            return Err(AsrError::Cancelled);
        }
        if windows.is_empty() {
            return Ok(());
        }
        self.in_order(&windows)?;
        self.job.layout().extend(&windows);
        self.queue(&windows);
        Ok(())
    }

    fn seal(mut self: Box<Self>, windows: Vec<WindowSpec>) -> Result<(), AsrError> {
        if self.job.cancel.is_cancelled() {
            return Err(AsrError::Cancelled);
        }
        if windows.is_empty() && self.next > 0 {
            return Err(AsrError::Unsupported(
                "the native backend takes an open job's last window with its seal".into(),
            ));
        }
        self.in_order(&windows)?;
        {
            let mut layout = self.job.layout();
            layout.extend(&windows);
            layout.seal(audio_len_s(&*self.source));
        }
        self.sealed = true;
        if !windows.is_empty() {
            self.queue(&windows);
        }
        Ok(())
    }
}

impl Drop for NativeOpenJob {
    fn drop(&mut self) {
        if !self.sealed {
            // The feed drops the job's queued windows, the executor fails those it admits, and
            // the delivery thread builds none of them.
            self.job.cancel.cancel();
        }
    }
}
