//! One session's diarization stream: which windows are due, their audio, and what one window's
//! segmentation and embeddings turn into (`ot-diart`'s clustering, aggregation and binarisation,
//! then the generic numbers and turns of its `Labeller`).
//!
//! **Time.** diart's loop starts with a full window at time 0 (`rearrange_audio_stream` emits
//! the first chunk once it holds `duration` seconds). A live session cannot wait 10 s for its
//! first speaker, so the stream is the session's audio after `lead = window - step` seconds of
//! silence: window `k` ends at session sample `(k + 1) * step`, the first one after half a
//! second of audio, and the part of a window before the session's sample 0 is zeros. In
//! diarizer time this is diart's loop exactly (window `k` starts at `k * step`); events are
//! moved back by `lead` into session time. Audio the ring no longer holds is read as silence,
//! so the windows always tile the stream and the aggregation stays diart's.
//!
//! **Consolidation** (when on): every window's placed, long local speakers go to the session's
//! [`Consolidator`]; a join two passes agreed on merges the two centres, gives the old number's
//! centres the new one and is sent as `speaker_relabel` after the window's own events.

use std::sync::Arc;

use ot_diart::{
    DiartError, Embeddings, LabelEvent, Labeller, OnlineDiarizer as DiartStream, Segmentation,
    TickOutput,
};

use super::consolidate::{ConsolidationSettings, Consolidator};
use super::models::LocalSegmentation;
use crate::clock::SessionTime;
use crate::parts::SpeakerCentroid;
use crate::protocol::{RelabelReason, SAMPLE_RATE, ServerEvent};
use crate::ring::PcmRing;

/// The window geometry every stream of one diarizer shares.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(super) struct Geometry {
    /// Samples of one window.
    pub(super) window: u64,
    /// Samples between two windows.
    pub(super) step: u64,
}

impl Geometry {
    /// Silence ahead of the session's audio: the first window ends `step` into the session.
    fn lead(self) -> u64 {
        self.window.saturating_sub(self.step)
    }

    fn lead_s(self) -> f64 {
        seconds(self.lead())
    }

    /// Session sample one past the end of window `k`.
    fn end_of(self, k: u64) -> u64 {
        (k + 1) * self.step
    }
}

fn seconds(samples: u64) -> f64 {
    samples as f64 / f64::from(SAMPLE_RATE)
}

/// One window of one stream, read out of the ring for this tick.
#[derive(Debug)]
pub(super) struct DueWindow {
    /// Its index in the stream.
    pub(super) k: u64,
    /// Its audio, `window` samples, f32 in `[-1, 1)`.
    pub(super) audio: Arc<[f32]>,
}

/// One session's stream.
#[derive(Debug)]
pub(super) struct Stream {
    geometry: Geometry,
    diart: DiartStream,
    labels: Labeller,
    ring: Arc<PcmRing>,
    /// The next window to run.
    next: u64,
    /// End of the newest region diart answered for, diarizer seconds: its output up to here
    /// never changes (consecutive ticks tile the time axis).
    settled: f64,
    /// Mean activation over a window that makes a local speaker long (diart `rho_update`).
    rho_update: f64,
    /// `None` when consolidation is off.
    consolidator: Option<Consolidator>,
}

impl Stream {
    /// A stream at its start; `diart` is a fresh diarizer of the session's settings, `rho_update`
    /// its clustering's, and `consolidation` `None` when consolidation is off.
    pub(super) fn new(
        geometry: Geometry,
        diart: DiartStream,
        ring: Arc<PcmRing>,
        rho_update: f64,
        consolidation: Option<ConsolidationSettings>,
    ) -> Self {
        Self {
            geometry,
            diart,
            labels: Labeller::new(),
            ring,
            next: 0,
            settled: 0.0,
            rho_update,
            consolidator: consolidation.map(Consolidator::new),
        }
    }

    /// The windows complete by session sample `heard`, oldest first, at most `max`.
    pub(super) fn due(&self, heard: u64, max: usize) -> Vec<DueWindow> {
        let g = self.geometry;
        (self.next..)
            .take(max)
            .take_while(|&k| g.end_of(k) <= heard)
            .map(|k| DueWindow {
                k,
                audio: self.read(k),
            })
            .collect()
    }

    /// Window `k`'s audio: zeros before the session's sample 0 and wherever the ring has
    /// already dropped the span.
    fn read(&self, k: u64) -> Arc<[f32]> {
        let g = self.geometry;
        let window = usize::try_from(g.window).unwrap_or(usize::MAX);
        let mut out = vec![0.0_f32; window];
        let end = g.end_of(k);
        let start = end.saturating_sub(g.window);
        let pad = usize::try_from(g.window - (end - start)).unwrap_or(0);
        let read = self.ring.read_from(start, window - pad);
        let offset = pad + usize::try_from(read.start - start).unwrap_or(0);
        for (slot, s) in out[offset.min(window)..].iter_mut().zip(&read.samples) {
            *slot = f32::from(*s) / 32_768.0;
        }
        out.into()
    }

    /// Runs window `k` (the next one) through diart and returns the events it settles, in
    /// session time. A window the clustering rejects is skipped with nothing emitted.
    pub(super) fn apply(
        &mut self,
        k: u64,
        seg: &Segmentation,
        emb: &Embeddings,
    ) -> Result<Vec<ServerEvent>, DiartError> {
        self.next = k + 1;
        let start = seconds(k * self.geometry.step);
        let tick = self.diart.step(start, seg, emb)?;
        self.settled = self.settled.max(tick.region.end);
        let mut events = self.events(&tick);
        self.observe(start, seg, emb);
        events.extend(self.consolidate(start + seconds(self.geometry.window)));
        Ok(events)
    }

    /// Hands the window's placed, long local speakers to the consolidator.
    fn observe(&mut self, start: f64, seg: &Segmentation, emb: &Embeddings) {
        let (Some(c), Some(map)) = (self.consolidator.as_mut(), self.diart.assignment()) else {
            return;
        };
        let rho = self.rho_update as f32;
        let frames = seg.frames().max(1) as f32;
        for local in 0..seg.speakers() {
            let Some(center) = map.target(local) else {
                continue;
            };
            if seg.column(local).sum::<f32>() / frames >= rho {
                c.observe(start, center, emb.row(local));
            }
        }
    }

    /// Runs a consolidation pass when one is due at diarizer time `now` and applies the joins it
    /// confirmed: one `speaker_relabel` each.
    fn consolidate(&mut self, now: f64) -> Vec<ServerEvent> {
        let Some(c) = self.consolidator.as_mut() else {
            return Vec::new();
        };
        let labels = &self.labels;
        let joins = c.tick(now, |center| labels.number(center));
        joins
            .into_iter()
            .filter_map(|(from, to)| self.join(from, to))
            .collect()
    }

    /// Speaker `from` is `to` from now on: their live centres merge and the numbers follow.
    fn join(&mut self, from: u32, to: u32) -> Option<ServerEvent> {
        let live = |s: &Self, n: u32| {
            s.labels
                .centers_of(n)
                .into_iter()
                .find(|&c| s.diart.clustering().center(c).is_some())
        };
        let (into, gone) = (live(self, to)?, live(self, from)?);
        if let Err(e) = self.diart.merge_centers(into, gone) {
            tracing::warn!(error = %e, from, to, "live consolidation could not merge two speakers");
            return None;
        }
        self.labels
            .relabel(from, to)
            .then_some(ServerEvent::SpeakerRelabel {
                from,
                to,
                reason: RelabelReason::Consolidation,
            })
    }

    /// The user confirmed an identity for `speaker` (`true`) or cleared it: consolidation never
    /// relabels a confirmed speaker.
    pub(super) fn pin(&mut self, speaker: u32, pinned: bool) {
        if let Some(c) = self.consolidator.as_mut() {
            c.pin(speaker, pinned);
        }
    }

    /// Passes over window `k` without running it.
    pub(super) fn pass(&mut self, k: u64) {
        self.next = self.next.max(k + 1);
    }

    fn events(&mut self, tick: &TickOutput) -> Vec<ServerEvent> {
        let lead = self.geometry.lead_s();
        self.labels
            .ingest(tick)
            .into_iter()
            .filter_map(|e| session_event(e, lead))
            .collect()
    }

    /// Session time of the newest window run.
    pub(super) fn at(&self) -> SessionTime {
        SessionTime::from_sample(
            self.next
                .checked_sub(1)
                .map_or(0, |k| self.geometry.end_of(k)),
        )
    }

    /// Session seconds up to which the turns sent are final.
    pub(super) fn settled(&self) -> f64 {
        (self.settled - self.geometry.lead_s()).max(0.0)
    }

    /// Every numbered speaker's running centroid, for the voiceprint matcher.
    pub(super) fn centroids(&self) -> Vec<SpeakerCentroid> {
        self.labels
            .centroids(self.diart.clustering())
            .into_iter()
            .map(|c| SpeakerCentroid {
                speaker: c.speaker,
                sum: c.sum.iter().map(|&v| v as f32).collect(),
                evidence_s: c.evidence_s as f32,
            })
            .collect()
    }

    /// The session ends: every open turn is confirmed.
    pub(super) fn finish(&mut self) -> Vec<ServerEvent> {
        let lead = self.geometry.lead_s();
        self.labels
            .finish()
            .into_iter()
            .filter_map(|e| session_event(e, lead))
            .collect()
    }
}

/// A label event moved back by `lead` into session time; a turn wholly inside the silence
/// before the session (where nothing can be heard) is dropped.
fn session_event(e: LabelEvent, lead: f64) -> Option<ServerEvent> {
    match e {
        LabelEvent::Speaker {
            speaker,
            first_heard,
        } => Some(ServerEvent::Speaker {
            speaker,
            first_heard: (first_heard - lead).max(0.0),
        }),
        LabelEvent::Turn {
            start,
            end,
            speaker,
            provisional,
        } => (end > lead).then(|| ServerEvent::Turn {
            start: (start - lead).max(0.0),
            end: end - lead,
            speaker,
            provisional,
        }),
    }
}

/// A window's local segmentation as diart reads it; a window with none is silence (one local
/// speaker that is never active), `frames` long.
///
/// # Errors
///
/// [`DiartError::Shape`] when the model's matrix is not `frames x speakers`.
pub(super) fn segmentation(
    seg: Option<&LocalSegmentation>,
    frames: usize,
) -> Result<Segmentation, DiartError> {
    match seg {
        Some(s) => Segmentation::new(s.frames, s.speakers, s.values.clone()),
        None => Segmentation::new(frames, 1, vec![0.0; frames]),
    }
}
