//! What the re-decode decoders that run on an [`AsrBackend`] share: one window of live audio as
//! a job on the engine's backend, many windows in flight at once, and the backend's segments as
//! the commit policy's [`Decoded`].
//!
//! Each window is its own job (own context, own bounded result channel, window index 0): the
//! windows of one batch differ in language and prompt, and an options set belongs to a whole
//! submission. All of a batch's jobs are queued before the first answer is awaited, so the
//! backend's scheduler still packs them together.

use std::ops::Range;
use std::sync::Arc;

use ot_engine_asr::{
    AsrBackend, AsrError, AsrOptions, DeadlineElapsed, PcmError, PcmRead, Segment, Submission,
    WindowResult, WindowSpec, window_channel,
};
use ot_engine_audio::spool::check_range;
use ot_engine_core::JobCtx;

use super::decoder::{Decoded, TimedWord};
use crate::error::LiveError;
use crate::protocol::SAMPLE_RATE;

/// Makes the context of one window's job, given the seconds of audio the window holds. Each
/// context needs a fresh job id: the backend keeps a job's results channel for the job's life.
/// Admission (what the window is charged), class `Live` and the deadline are the server's to
/// decide; the deadline is the one the decoder waits to.
pub type JobSource = Arc<dyn Fn(f64) -> Result<JobCtx, LiveError> + Send + Sync>;

/// The seconds of audio in `samples`, for [`JobSource`].
pub(super) fn seconds_of(samples: &[i16]) -> f64 {
    samples.len() as f64 / f64::from(SAMPLE_RATE)
}

/// One window's samples as the spool the backend reads.
pub(super) struct WindowPcm(Vec<i16>);

impl WindowPcm {
    pub(super) fn new(samples: &[i16]) -> Self {
        Self(samples.to_vec())
    }

    /// The window as the one span of a job.
    pub(super) fn spec(&self) -> WindowSpec {
        WindowSpec {
            index: 0,
            spans: std::iter::once(0..self.0.len() as u64).collect(),
        }
    }

    fn slice(&self, range: &Range<u64>, want: usize) -> Result<&[i16], PcmError> {
        check_range(range, want, self.watermark())?;
        let start = usize::try_from(range.start).unwrap_or(usize::MAX);
        Ok(&self.0[start..start + want])
    }
}

impl PcmRead for WindowPcm {
    fn watermark(&self) -> u64 {
        self.0.len() as u64
    }

    fn is_complete(&self) -> bool {
        true
    }

    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        let src = self.slice(&range, out.len())?;
        for (o, s) in out.iter_mut().zip(src) {
            *o = f32::from(*s) / 32768.0;
        }
        Ok(())
    }

    fn read_s16(&self, range: Range<u64>, out: &mut [i16]) -> Result<(), PcmError> {
        out.copy_from_slice(self.slice(&range, out.len())?);
        Ok(())
    }
}

/// One window to run: its audio and the options of its job.
pub(super) struct WindowJob<'a> {
    pub(super) samples: &'a [i16],
    pub(super) opts: AsrOptions,
}

/// Runs every window as a job on `backend`; the result at index `i` answers `windows[i]`. A
/// window that could not be queued or failed carries its own error; one still unanswered at its
/// job's deadline is failed, and its job cancelled so the backend stops work on it.
pub(super) fn run_windows(
    backend: &dyn AsrBackend,
    jobs: &JobSource,
    windows: &[WindowJob<'_>],
) -> Vec<Result<WindowResult, LiveError>> {
    let queued: Vec<_> = windows
        .iter()
        .map(|w| {
            let (sink, stream) = window_channel(1);
            let ctx = jobs(seconds_of(w.samples))?;
            let pcm = WindowPcm::new(w.samples);
            let spec = pcm.spec();
            backend
                .submit_shared(
                    &ctx,
                    Arc::new(pcm),
                    &w.opts,
                    Submission {
                        windows: vec![spec],
                        sink,
                    },
                )
                .map_err(|e| failed(&e))?;
            Ok((ctx, stream))
        })
        .collect();
    queued
        .into_iter()
        .map(|queued| {
            let (ctx, mut stream) = queued?;
            match stream.blocking_recv_until(ctx.deadline.into_std()) {
                Ok(Some(Ok(result))) => Ok(result),
                Ok(Some(Err(f))) => Err(failed(&f.error)),
                Ok(None) => Err(LiveError::Failed("the window had no answer".to_owned())),
                Err(DeadlineElapsed) => {
                    ctx.cancel.cancel();
                    Err(LiveError::Failed(
                        "the window was not answered before its deadline".to_owned(),
                    ))
                }
            }
        })
        .collect()
}

/// A backend error as the live part reports it.
pub(super) fn failed(e: &AsrError) -> LiveError {
    LiveError::Failed(e.to_string())
}

/// The primary language subtag, lower case: `pt-BR` is `pt`.
pub(super) fn primary_language(language: &str) -> String {
    language
        .split('-')
        .next()
        .unwrap_or(language)
        .to_lowercase()
}

/// The backend's segments as the commit policy's input: window-relative words (a job's span
/// starts at sample 0, so the backend's times already are) and where each segment ends. `text`
/// turns a backend word into the text the policy compares.
pub(super) fn decoded(segments: &[Segment], text: impl Fn(&str) -> String) -> Decoded {
    let words = segments
        .iter()
        .flat_map(|s| &s.words)
        .map(|w| TimedWord {
            start: w.start_s,
            end: w.end_s,
            text: text(&w.text),
            conf: w.probability,
        })
        .collect();
    Decoded {
        words,
        segment_ends: segments.iter().map(|s| s.end_s).collect(),
        alignatt: None,
    }
}
