//! Who is talking: one generic speaker's identity state across ticks. Pure; no index, no
//! clock, no I/O.
//!
//! Each tick the caller gives the top two profiles of the speaker's **L2-normalised** running
//! centroid (the normalisation is [`super::index::UnitQuery`], which is the only way to ask the
//! index, so a score here is always a raw cosine) and the speaker's clean speech seconds. The
//! rules, from the Wave 4 plan §10.3 with Python's bands (`LiveBands`):
//!
//! - a *candidate* has `s1 >= medium`, `s1 - s2 >= margin` and enough evidence; its band is
//!   HIGH from `high` up, MEDIUM below;
//! - it is *shown* after `hold_ticks` consecutive ticks with the same top profile and band;
//! - a shown profile is *withdrawn* when its own score is below `floor - hysteresis` for
//!   `hold_ticks` consecutive ticks (a profile outside the top two counts as below), or when the
//!   profile is deleted or the index is lost;
//! - HIGH under `name_unconfirmed` is `speaker_identity{unconfirmed}`; HIGH under
//!   `suggestion_only` (the default until T11 measures HIGH-band precision, H-2) and MEDIUM are
//!   `speaker_suggestion`s. Nothing here ever applies a name: every event waits for a click;
//! - a speaker the user pinned gets no further events.

use uuid::Uuid;

use super::index::Top2;
use super::source::Bands;
use crate::protocol::{Band, IdentityDisplay, ServerEvent, WithdrawReason};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Key {
    profile: Uuid,
    band: Band,
}

/// What one tick tells about one speaker.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Observation {
    /// The two best profiles for the speaker's centroid.
    pub top: Top2,
    /// The speaker's clean speech, seconds.
    pub evidence_s: f32,
}

/// One speaker's state.
#[derive(Debug, Default)]
pub struct IdState {
    shown: Option<Key>,
    candidate: Option<(Key, u32)>,
    below: u32,
    pinned: bool,
}

const fn floor(band: Band, bands: &Bands) -> f32 {
    match band {
        Band::High => bands.high,
        Band::Medium => bands.medium,
    }
}

fn score_of(top: &Top2, profile: &Uuid) -> Option<f32> {
    [top.first, top.second]
        .into_iter()
        .flatten()
        .find(|h| &h.profile == profile)
        .map(|h| h.score)
}

/// A profile that qualifies to be shown.
#[derive(Debug, Clone, Copy)]
struct Candidate {
    key: Key,
    confidence: f32,
    margin: f32,
}

/// The candidate `obs` makes, if any.
fn qualify(bands: &Bands, obs: &Observation) -> Option<Candidate> {
    let best = obs.top.first?;
    let margin = best.score - obs.top.second.map_or(-1.0, |h| h.score);
    let enough = best.score >= bands.medium
        && margin >= bands.margin
        && obs.evidence_s >= bands.min_evidence_s;
    enough.then(|| {
        let band = if best.score >= bands.high {
            Band::High
        } else {
            Band::Medium
        };
        Candidate {
            key: Key {
                profile: best.profile,
                band,
            },
            confidence: best.score,
            margin,
        }
    })
}

fn withdrawn(speaker: u32, profile: Uuid, reason: WithdrawReason) -> ServerEvent {
    ServerEvent::SpeakerIdentityWithdrawn {
        speaker,
        profile_uuid: profile.to_string(),
        reason,
    }
}

impl IdState {
    /// The profile on screen for this speaker.
    #[must_use]
    pub fn shown_profile(&self) -> Option<Uuid> {
        self.shown.map(|k| k.profile)
    }

    /// The user confirmed a profile for this speaker (`true`), or cleared it. Whatever was
    /// shown is the client's to remove: it sent the pin.
    pub const fn set_pinned(&mut self, pinned: bool) {
        self.pinned = pinned;
        self.shown = None;
        self.candidate = None;
        self.below = 0;
    }

    /// Takes one tick; returns the events it causes, in order.
    pub fn tick(
        &mut self,
        speaker: u32,
        bands: &Bands,
        display: IdentityDisplay,
        obs: &Observation,
    ) -> Vec<ServerEvent> {
        if self.pinned {
            return Vec::new();
        }
        let hold = bands.hold_ticks.max(1);
        let mut events = Vec::new();
        if let Some(shown) = self.shown {
            let holds = score_of(&obs.top, &shown.profile)
                .is_some_and(|s| s >= floor(shown.band, bands) - bands.hysteresis);
            self.below = if holds { 0 } else { self.below + 1 };
            if self.below >= hold {
                events.push(withdrawn(
                    speaker,
                    shown.profile,
                    WithdrawReason::Hysteresis,
                ));
                self.shown = None;
                self.below = 0;
            }
        }
        let Some(found) = qualify(bands, obs) else {
            self.candidate = None;
            return events;
        };
        let key = found.key;
        let held = match self.candidate {
            Some((k, n)) if k == key => n.saturating_add(1),
            _ => 1,
        };
        self.candidate = Some((key, held));
        if held >= hold && self.shown != Some(key) {
            if let Some(old) = self.shown.filter(|o| o.profile != key.profile) {
                events.push(withdrawn(speaker, old.profile, WithdrawReason::Hysteresis));
            }
            self.shown = Some(key);
            self.below = 0;
            events.push(show(speaker, &found, obs.evidence_s, display));
        }
        events
    }

    /// `profile` is no longer in the index: withdraws it if it is on screen and forgets it as
    /// a candidate.
    pub fn profile_gone(&mut self, speaker: u32, profile: &Uuid) -> Option<ServerEvent> {
        if self.candidate.is_some_and(|(k, _)| &k.profile == profile) {
            self.candidate = None;
        }
        if self.shown.is_some_and(|k| &k.profile == profile) {
            self.reset();
            return Some(withdrawn(speaker, *profile, WithdrawReason::ProfileDeleted));
        }
        None
    }

    /// The index is gone (dropped, or voiceprints no longer allowed): withdraws whatever is on
    /// screen.
    pub fn index_lost(&mut self, speaker: u32) -> Option<ServerEvent> {
        let shown = self.shown?;
        self.reset();
        Some(withdrawn(
            speaker,
            shown.profile,
            WithdrawReason::IndexStale,
        ))
    }

    const fn reset(&mut self) {
        self.shown = None;
        self.candidate = None;
        self.below = 0;
    }
}

fn show(speaker: u32, found: &Candidate, evidence_s: f32, display: IdentityDisplay) -> ServerEvent {
    let profile_uuid = found.key.profile.to_string();
    if found.key.band == Band::High && display == IdentityDisplay::NameUnconfirmed {
        ServerEvent::SpeakerIdentity {
            speaker,
            profile_uuid,
            confidence: found.confidence,
            unconfirmed: true,
        }
    } else {
        ServerEvent::SpeakerSuggestion {
            speaker,
            profile_uuid,
            confidence: found.confidence,
            band: found.key.band,
            margin: found.margin,
            evidence_s,
        }
    }
}
