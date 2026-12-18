//! The session archive: every sample the socket delivered, as complete segment objects
//! (the live archive design notes §4).
//!
//! The session's PCM is cut into `segment_samples` pieces (10 s by default) and each is written
//! with one PUT to `live-parts/<file_uuid>/<first_sample:012>.s16le`: raw s16le, mono, 16 kHz,
//! no header. The key is the segment's place in session time, so a listing is already in time
//! order and a crash loses at most the segment being filled plus the pending queue. After the
//! session the API assembles `live/<file_uuid>/audio.wav` with the true WAV header (the
//! concatenation pipeline of Amazon Chime SDK media pipelines) and deletes the segments.
//!
//! `segmenter` cuts frames into segments and keeps every sample at its index (a gap longer
//! than a second is a hole, never a shift); `uploader` holds the bounded pending queue, the
//! PUTs, their retries and the `degraded` events. The engine needs `s3:PutObject` on
//! `live-parts/*` and nothing else: it never reads, lists or deletes. A revoked session stops
//! writing at once ([`ArchiveSession::abort`]); the API removes what it wrote.
//!
//! Docs: <https://docs.rs/object_store/0.14.2/object_store/trait.ObjectStore.html> (`put_opts`),
//! <https://docs.rs/object_store/0.14.2/object_store/enum.PutMode.html>,
//! <https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html>,
//! <https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html>.

mod segmenter;
#[cfg(test)]
mod tests;
mod uploader;

use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::time::Duration;

use object_store::ObjectStore;
use tokio::task::JoinHandle;
use tokio_util::sync::CancellationToken;

use crate::error::LiveError;
use crate::parts::{Archive, ArchiveCfg, ArchiveOutcome, ArchiveSession};
use crate::protocol::SAMPLE_RATE;
use segmenter::Segmenter;
use uploader::{Limits, Pending, Uploader};

/// The root the engine writes segments under (the API assembles `live/<file_uuid>/audio.wav`).
/// The key layout is a contract with `backend/app/services/live/archive_keys.py`: both sides are
/// tested against `tests/fixtures/archive_keys_golden.json`.
pub(crate) const PARTS_ROOT: &str = "live-parts";
/// Extension of a segment object: raw s16le, mono, 16 kHz, no header.
pub(crate) const SEGMENT_EXTENSION: &str = ".s16le";
/// Zero-padded decimal digits of the first-sample index in a segment key.
pub(crate) const SEGMENT_DIGITS: usize = 12;

/// The prefix of every segment of one file.
#[must_use]
pub(crate) fn parts_prefix(file_uuid: &str) -> String {
    format!("{PARTS_ROOT}/{file_uuid}/")
}

/// The key of the segment whose first sample is `first_sample` (16 kHz session time); `None`
/// when the index does not fit [`SEGMENT_DIGITS`] digits.
#[must_use]
pub(crate) fn segment_key(file_uuid: &str, first_sample: u64) -> Option<String> {
    (first_sample < 10_u64.pow(SEGMENT_DIGITS as u32)).then(|| {
        format!(
            "{}{first_sample:0width$}{SEGMENT_EXTENSION}",
            parts_prefix(file_uuid),
            width = SEGMENT_DIGITS
        )
    })
}

/// `(file_uuid, first_sample)` of a segment key; `None` for any other key.
#[cfg(test)]
#[must_use]
pub(crate) fn parse_segment_key(key: &str) -> Option<(&str, u64)> {
    let rest = key.strip_prefix(PARTS_ROOT)?.strip_prefix('/')?;
    let (file_uuid, name) = rest.split_once('/')?;
    let digits = name.strip_suffix(SEGMENT_EXTENSION)?;
    let uuid_ok = file_uuid.len() == 36
        && file_uuid.bytes().enumerate().all(|(i, b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_digit() || (b'a'..=b'f').contains(&b),
        });
    (uuid_ok && digits.len() == SEGMENT_DIGITS && digits.bytes().all(|b| b.is_ascii_digit()))
        .then(|| digits.parse().ok().map(|n| (file_uuid, n)))?
}

/// How sessions' segments are cut, queued and retried.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ArchiveSettings {
    /// Samples in one segment (`live.archive.segment_s` × 16 kHz).
    pub segment_samples: u64,
    /// Samples the pending queue holds, the segment being written included
    /// (`live.archive.max_pending_s`); at least two segments.
    pub max_pending_samples: u64,
    /// Further tries of a segment after `object_store`'s own retries (`live.archive.segment_retries`).
    pub segment_retries: u32,
    /// Pending samples past which the user is told the archive is delayed
    /// (`live.archive.delayed_after_s`).
    pub delayed_after_samples: u64,
    /// Wait before a segment's second try; it doubles up to 15 s.
    pub retry_backoff: Duration,
    /// How long `finish` waits for the queue to drain (`shutdown.drain_s`); what is still
    /// pending then is a hole.
    pub drain: Duration,
}

impl ArchiveSettings {
    /// Settings from the config's seconds.
    #[must_use]
    pub fn from_seconds(
        segment_s: u32,
        max_pending_s: u32,
        segment_retries: u32,
        delayed_after_s: u32,
        drain: Duration,
    ) -> Self {
        let rate = u64::from(SAMPLE_RATE);
        let segment_samples = u64::from(segment_s.max(1)) * rate;
        Self {
            segment_samples,
            max_pending_samples: (u64::from(max_pending_s) * rate).max(2 * segment_samples),
            segment_retries,
            delayed_after_samples: u64::from(delayed_after_s) * rate,
            retry_backoff: Duration::from_secs(1),
            drain,
        }
    }
}

impl Default for ArchiveSettings {
    /// The shipped defaults (`engine/config/defaults.toml` `[live.archive]`).
    fn default() -> Self {
        Self::from_seconds(10, 120, 5, 30, Duration::from_secs(25))
    }
}

/// Writes sessions' audio to an object store.
#[derive(Debug, Clone)]
pub struct LiveArchive {
    store: Arc<dyn ObjectStore>,
    settings: ArchiveSettings,
}

impl LiveArchive {
    /// An archive in `store`.
    #[must_use]
    pub fn new(store: Arc<dyn ObjectStore>, settings: ArchiveSettings) -> Self {
        Self { store, settings }
    }
}

impl Archive for LiveArchive {
    fn open(&self, cfg: &ArchiveCfg) -> Result<Box<dyn ArchiveSession>, LiveError> {
        let s = self.settings;
        if segment_key(&cfg.file_uuid, 0)
            .is_none_or(|k| object_store::path::Path::parse(k).is_err())
        {
            return Err(LiveError::Failed(format!(
                "no archive key for file {:?}",
                cfg.file_uuid
            )));
        }
        let pending = Arc::new(Pending::new(
            cfg.sink.clone(),
            Limits {
                segment_samples: s.segment_samples,
                max_pending_samples: s.max_pending_samples.max(2 * s.segment_samples),
                delayed_after_samples: s.delayed_after_samples,
            },
        ));
        let stop = CancellationToken::new();
        let uploader = Uploader {
            store: Arc::clone(&self.store),
            file_uuid: cfg.file_uuid.clone(),
            prefix: parts_prefix(&cfg.file_uuid),
            retries: s.segment_retries,
            backoff: s.retry_backoff,
        };
        let task = tokio::spawn(uploader.run(Arc::clone(&pending), stop.clone()));
        Ok(Box::new(Session {
            segmenter: Segmenter::new(usize::try_from(s.segment_samples).unwrap_or(usize::MAX)),
            pending: Arc::clone(&pending),
            task,
            stop,
            drain: s.drain,
            _closer: Closer(pending),
        }))
    }
}

/// Closes the queue when the session goes away by any path, so the uploader writes what is
/// queued and ends instead of waiting for ever (the session task panicked, say).
struct Closer(Arc<Pending>);

impl Drop for Closer {
    fn drop(&mut self) {
        self.0.close();
    }
}

struct Session {
    segmenter: Segmenter,
    pending: Arc<Pending>,
    task: JoinHandle<ArchiveOutcome>,
    /// Stops the uploader: no PUT starts after it, and the one in flight is abandoned.
    stop: CancellationToken,
    drain: Duration,
    _closer: Closer,
}

impl ArchiveSession for Session {
    fn on_frame(&mut self, first_sample: u64, samples: &[i16]) {
        let pending = &self.pending;
        self.segmenter
            .push(first_sample, samples, &mut |p| pending.push(p));
    }

    fn abort(self: Box<Self>) -> Pin<Box<dyn Future<Output = ()> + Send>> {
        let Self {
            task,
            stop,
            _closer,
            ..
        } = *self;
        stop.cancel();
        drop(_closer);
        Box::pin(async move {
            if let Err(e) = task.await {
                tracing::warn!(error = %e, "live archive task failed while aborting");
            }
        })
    }

    fn finish(self: Box<Self>) -> Pin<Box<dyn Future<Output = ArchiveOutcome> + Send>> {
        let Self {
            mut segmenter,
            pending,
            mut task,
            stop,
            drain,
            _closer,
        } = *self;
        segmenter.flush(&mut |p| pending.push(p));
        drop(_closer);
        Box::pin(async move {
            let done = match tokio::time::timeout(drain, &mut task).await {
                Ok(done) => done,
                Err(_) => {
                    tracing::warn!(
                        "live archive not drained in time; the rest is recorded as holes"
                    );
                    stop.cancel();
                    task.await
                }
            };
            done.unwrap_or_else(|e| {
                tracing::warn!(error = %e, "live archive task failed");
                ArchiveOutcome::none()
            })
        })
    }
}
