//! The seams the other Wave 4 lanes plug into (§3.7), besides the ASR seam in `asr`.
//!
//! A part that is `None` in [`LiveParts`] is a real product state, not a stub: no ASR engine
//! for the language means diarization only (MP §6.3), `vp = false` means no matcher, and an
//! engine with no archive configured keeps no copy. Every part that does model work owns an OS
//! thread and is fed over bounded channels; the calls below come from the session task and
//! must not block.

use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

use tokio::sync::watch;

use crate::asr::LiveAsr;
use crate::clock::SessionTime;
use crate::error::LiveError;
use crate::protocol::IdentityDisplay;
use crate::ring::PcmRing;
use crate::sink::EventSink;

/// What a session's diarizer needs (L4-C).
#[derive(Debug, Clone)]
pub struct DiarSessionCfg {
    /// The live session uuid.
    pub session_uuid: String,
    /// Where events go.
    pub sink: EventSink,
    /// The session's PCM ring, which the diarizer reads its windows from.
    pub ring: Arc<PcmRing>,
    /// Where the diarizer publishes its speakers' running centroids every tick, for the
    /// voiceprint matcher.
    pub centroids: CentroidFeed,
}

/// One diarization tick's running centroids.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct CentroidTick {
    /// Session time of the tick.
    pub at: SessionTime,
    /// Every speaker heard so far, with its running sum.
    pub speakers: Vec<SpeakerCentroid>,
}

/// The diarizer's side of the hand-off to the voiceprint matcher: a
/// [`tokio::sync::watch`] channel, which keeps only the newest tick. A centroid is a running
/// sum, so a tick the session has not forwarded yet is superseded by the next one, never
/// queued behind it. Publishing never blocks and is safe from any thread.
///
/// Docs: <https://docs.rs/tokio/1.54.1/tokio/sync/watch/index.html>.
#[derive(Debug, Clone)]
pub struct CentroidFeed(watch::Sender<CentroidTick>);

impl CentroidFeed {
    /// A feed and the receiver the session task forwards from.
    #[must_use]
    pub fn channel() -> (Self, watch::Receiver<CentroidTick>) {
        let (tx, rx) = watch::channel(CentroidTick::default());
        (Self(tx), rx)
    }

    /// A tick at `at` with every speaker's running centroid. Call it every diarization tick.
    pub fn publish(&self, at: SessionTime, speakers: Vec<SpeakerCentroid>) {
        self.0.send_replace(CentroidTick { at, speakers });
    }
}

/// Online diarization (L4-C).
pub trait LiveDiarizer: Send + Sync {
    /// Opens a session.
    fn open(&self, cfg: &DiarSessionCfg) -> Box<dyn DiarSession>;
}

/// One session's diarizer.
pub trait DiarSession: Send {
    /// New audio is in the ring up to `now`. Must not block.
    fn on_audio(&mut self, ring: &PcmRing, now: SessionTime);
    /// The user confirmed an identity for generic speaker `speaker` (`true`) or cleared it; a
    /// diarizer that relabels speakers never relabels a confirmed one. Must not block.
    fn on_pin(&mut self, _speaker: u32, _pinned: bool) {}
    /// The session is stopping.
    fn on_stop(&mut self);
}

/// What a session's voiceprint matcher needs (L4-G).
#[derive(Debug, Clone)]
pub struct IdSessionCfg {
    /// The live token, presented to Python on every `LiveControl` call.
    pub session_token: String,
    /// The token's fairness key: the owner part of the session's voiceprint scope.
    pub owner: String,
    /// How a HIGH match is shown.
    pub identity_display: IdentityDisplay,
    /// Where events go.
    pub sink: EventSink,
}

/// The voiceprint matcher (L4-G).
pub trait IdentityMatcher: Send + Sync {
    /// Opens a session (loads or shares the owner's index).
    ///
    /// # Errors
    ///
    /// [`LiveError`] when the index cannot be loaded.
    fn open(&self, cfg: &IdSessionCfg) -> Result<Box<dyn IdSession>, LiveError>;
}

/// One generic speaker's running centroid, as the diarizer aggregates it.
#[derive(Debug, Clone, PartialEq)]
pub struct SpeakerCentroid {
    /// The generic speaker number.
    pub speaker: u32,
    /// The running sum of the speaker's embeddings (256 f32). The matcher normalises it; a sum
    /// that cannot be normalised is not matched.
    pub sum: Vec<f32>,
    /// Clean speech the sum rests on, seconds.
    pub evidence_s: f32,
}

/// One session's matcher.
pub trait IdSession: Send {
    /// A diarization tick at `at` changed these speakers' centroids. Must not block: the
    /// matcher queues it and drops it when it is behind, because the next tick carries newer
    /// sums.
    fn on_centroids(&mut self, at: SessionTime, speakers: &[SpeakerCentroid]);
    /// The user confirmed (or cleared) `profile_uuid` for generic speaker `speaker`.
    fn on_pin(&mut self, speaker: u32, profile_uuid: Option<&str>);
    /// The session is stopping.
    fn on_stop(&mut self);
}

/// What a session's archive needs (L4-E).
#[derive(Debug, Clone)]
pub struct ArchiveCfg {
    /// The live session uuid.
    pub session_uuid: String,
    /// The media file uuid.
    pub file_uuid: String,
    /// The live token, presented to Python on `Checkpoint` and `SessionEnded`.
    pub session_token: String,
    /// Where the archive's `degraded` events (`archive_delayed`, `archive_lost`) go.
    pub sink: EventSink,
}

/// The session archive and checkpoints (L4-E).
pub trait Archive: Send + Sync {
    /// Opens a session's archive.
    ///
    /// # Errors
    ///
    /// [`LiveError`] when the session's keys cannot be formed.
    fn open(&self, cfg: &ArchiveCfg) -> Result<Box<dyn ArchiveSession>, LiveError>;
}

/// A span of session time no segment object holds. Assembly fills it with silence, so time
/// stays aligned with the draft.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ArchiveHole {
    /// Sample index of the span's first sample (16 kHz session time).
    pub first_sample: u64,
    /// Span length, samples.
    pub samples: u64,
}

/// What an archive holds when its session is over: segment objects under `object_prefix`
/// (`live-parts/<file_uuid>/`), which the API assembles into the file's WAV.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ArchiveOutcome {
    /// The segments' prefix; empty when there is no archive.
    pub object_prefix: String,
    /// Samples of the session's PCM stream as assembly lays it out (holes included).
    pub total_samples: u64,
    /// Segment objects written.
    pub segments: u32,
    /// SHA-256 (hex) of that stream, each hole as zero samples; empty when there is no archive.
    pub pcm_sha256: String,
    /// Spans no segment holds, in time order; adjacent spans are merged.
    pub holes: Vec<ArchiveHole>,
    /// Every sample is in a segment object (no hole).
    pub complete: bool,
}

impl ArchiveOutcome {
    /// No archive (none configured, or the session was revoked).
    #[must_use]
    pub const fn none() -> Self {
        Self {
            object_prefix: String::new(),
            total_samples: 0,
            segments: 0,
            pcm_sha256: String::new(),
            holes: Vec::new(),
            complete: false,
        }
    }
}

/// One session's archive: it receives every sample, including spans ASR skipped.
pub trait ArchiveSession: Send {
    /// A frame written to the ring. Must not block.
    fn on_frame(&mut self, first_sample: u64, samples: &[i16]);
    /// The session ended: writes the rest within the drain deadline and reports what is held.
    fn finish(self: Box<Self>) -> Pin<Box<dyn Future<Output = ArchiveOutcome> + Send>>;
    /// The session was revoked: nothing pending is written and no write starts once this
    /// returns. The engine cannot delete; the API removes what was already written.
    fn abort(self: Box<Self>) -> Pin<Box<dyn Future<Output = ()> + Send>>;
}

/// Everything a session is built from; one per engine process.
#[derive(Clone, Default)]
pub struct LiveParts {
    /// The ASR engines this process serves (empty: diarization only).
    pub asr: Vec<Arc<dyn LiveAsr>>,
    /// Online diarization.
    pub diar: Option<Arc<dyn LiveDiarizer>>,
    /// The voiceprint matcher.
    pub ident: Option<Arc<dyn IdentityMatcher>>,
    /// The archive.
    pub archive: Option<Arc<dyn Archive>>,
}

impl std::fmt::Debug for LiveParts {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LiveParts")
            .field(
                "asr",
                &self.asr.iter().map(|a| a.kind()).collect::<Vec<_>>(),
            )
            .field("diar", &self.diar.is_some())
            .field("ident", &self.ident.is_some())
            .field("archive", &self.archive.is_some())
            .finish()
    }
}
