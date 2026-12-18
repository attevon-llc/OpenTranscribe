//! [`PcmRead`]: bounded, random-access reads of a job's PCM behind the writer's watermark.
//!
//! The VAD scan and the ASR backends read ranges from the one host copy of a recording while the
//! decoder may still be writing it. Nothing here hands out the whole recording: a reader asks for
//! a range below [`PcmRead::watermark`] into its own buffer.

use std::io;
use std::ops::Range;
use std::time::Duration;

use super::{Mark, PcmSpool, Shared, SpoolReader};

/// How a wait for the writer ended ([`PcmRead::wait_for_more`]).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Wait {
    /// The watermark passed the sample asked about, or the recording is complete: read again.
    Ready,
    /// The wait's time ran out with the writer still going.
    TimedOut,
    /// Nothing more will come: the writer was dropped before it finished, or the source does not
    /// grow.
    Ended,
}

/// Why a range of PCM could not be read.
#[derive(Debug, thiserror::Error)]
pub enum PcmError {
    /// The range reaches past what the writer has produced so far.
    #[error("samples {start}..{end} are past the {watermark} readable so far")]
    NotReady {
        /// First sample asked for.
        start: u64,
        /// One past the last sample asked for.
        end: u64,
        /// Samples readable now.
        watermark: u64,
    },
    /// The buffer's length differs from the range's, or the range is reversed.
    #[error("a buffer of {buffer} samples does not fit the range {start}..{end}")]
    Length {
        /// The buffer's length.
        buffer: usize,
        /// First sample asked for.
        start: u64,
        /// One past the last sample asked for.
        end: u64,
    },
    /// The file could not be read.
    #[error("PCM read failed: {0}")]
    Io(#[from] io::Error),
    /// A wait for a growing spool was called from a thread no tokio runtime can drive it on.
    #[error("a wait for the PCM writer needs a tokio runtime (call it from spawn_blocking)")]
    NoRuntime,
}

/// Bounded read access to a job's 16 kHz mono PCM behind the writer's watermark. Implemented by
/// [`SpoolReader`] (while decoding), [`PcmSpool`] (finished) and by test fakes.
pub trait PcmRead: Send + Sync {
    /// Samples readable now; grows while the decoder runs.
    fn watermark(&self) -> u64;

    /// Whether the writer has finished, so [`watermark`](Self::watermark) is the recording's
    /// length.
    fn is_complete(&self) -> bool;

    /// Blocks the calling thread until the watermark passes `seen` or the recording completes,
    /// for at most `timeout`. A reader of a source that does not grow answers at once; one that
    /// follows a writer ([`SpoolReader`]) parks on the writer's signal, so it must be called from
    /// a blocking-pool thread of the tokio runtime that drives the writer, never from an async
    /// task.
    ///
    /// # Errors
    ///
    /// [`PcmError::NoRuntime`] when a reader that follows a writer is called from a thread with
    /// no tokio runtime: it cannot wait there, and the recording has not ended.
    fn wait_for_more(&self, seen: u64, _timeout: Duration) -> Result<Wait, PcmError> {
        Ok(if self.watermark() > seen || self.is_complete() {
            Wait::Ready
        } else {
            Wait::Ended
        })
    }

    /// Reads `range` into `out` as f32 in [-1, 1).
    ///
    /// # Errors
    ///
    /// [`PcmError::Length`] when `out` does not fit `range`, [`PcmError::NotReady`] when the
    /// range ends past the watermark, [`PcmError::Io`] when the read fails.
    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError>;

    /// Reads `range` into `out` as s16.
    ///
    /// # Errors
    ///
    /// As [`read_f32`](Self::read_f32).
    fn read_s16(&self, range: Range<u64>, out: &mut [i16]) -> Result<(), PcmError>;
}

/// The checks every [`PcmRead`] makes before it reads: `out` holds exactly `range`, and the
/// range ends at or below `watermark`.
///
/// # Errors
///
/// [`PcmError::Length`] or [`PcmError::NotReady`].
pub fn check_range(range: &Range<u64>, buffer: usize, watermark: u64) -> Result<(), PcmError> {
    if range.end.checked_sub(range.start) != Some(buffer as u64) {
        return Err(PcmError::Length {
            buffer,
            start: range.start,
            end: range.end,
        });
    }
    if range.end > watermark {
        return Err(PcmError::NotReady {
            start: range.start,
            end: range.end,
            watermark,
        });
    }
    Ok(())
}

/// The two reads of [`PcmRead`] over a spool file: the range checked against the reader's
/// `watermark` ([`check_range`]), then read.
impl Shared {
    fn pcm_f32(&self, watermark: u64, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        check_range(&range, out.len(), watermark)?;
        Ok(self.read_f32(range, out)?)
    }

    fn pcm_s16(&self, watermark: u64, range: Range<u64>, out: &mut [i16]) -> Result<(), PcmError> {
        check_range(&range, out.len(), watermark)?;
        Ok(self.read_s16(range, out)?)
    }
}

impl PcmRead for PcmSpool {
    fn watermark(&self) -> u64 {
        self.len_samples()
    }

    fn is_complete(&self) -> bool {
        true
    }

    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        self.shared.pcm_f32(self.watermark(), range, out)
    }

    fn read_s16(&self, range: Range<u64>, out: &mut [i16]) -> Result<(), PcmError> {
        self.shared.pcm_s16(self.watermark(), range, out)
    }
}

impl PcmRead for SpoolReader {
    fn watermark(&self) -> u64 {
        self.shared.len()
    }

    fn is_complete(&self) -> bool {
        matches!(*self.rx.borrow(), Mark::Done(_))
    }

    /// Waits on the writer's `watch` channel (`Receiver::wait_for`), driven by
    /// `Handle::block_on`, which tokio documents for calling async code from a thread that
    /// `spawn_blocking` runs
    /// (<https://docs.rs/tokio/1.54.1/tokio/runtime/struct.Handle.html#method.block_on>). With no
    /// runtime on the calling thread the wait cannot be driven: an error, never a false `Ended`.
    fn wait_for_more(&self, seen: u64, timeout: Duration) -> Result<Wait, PcmError> {
        let ready = |mark: &Mark| match *mark {
            Mark::Open(n) => n > seen,
            Mark::Done(_) | Mark::Aborted => true,
        };
        let settled = |mark: Mark| match mark {
            Mark::Aborted => Wait::Ended,
            Mark::Open(_) | Mark::Done(_) => Wait::Ready,
        };
        let now = *self.rx.borrow();
        if ready(&now) {
            return Ok(settled(now));
        }
        let runtime = tokio::runtime::Handle::try_current().map_err(|_| PcmError::NoRuntime)?;
        let mut rx = self.rx.clone();
        Ok(
            match runtime.block_on(tokio::time::timeout(timeout, rx.wait_for(ready))) {
                Err(_elapsed) => Wait::TimedOut,
                Ok(Err(_closed)) => Wait::Ended,
                Ok(Ok(mark)) => settled(*mark),
            },
        )
    }

    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        self.shared.pcm_f32(self.watermark(), range, out)
    }

    fn read_s16(&self, range: Range<u64>, out: &mut [i16]) -> Result<(), PcmError> {
        self.shared.pcm_s16(self.watermark(), range, out)
    }
}
