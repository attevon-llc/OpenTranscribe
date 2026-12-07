//! One live session's side of the voiceprint matcher: its per-speaker identity states, and the
//! reconciliation of what is on screen with what the shared index holds now.
//!
//! Ticks are applied by the worker **while it holds the index's read lock** (see
//! `worker.rs`), and a deletion needs the write lock, so a profile is either gone before a
//! lookup (and never returned) or still there when its suggestion is emitted and withdrawn right
//! after by [`SessionCore::reconcile`], which the deletion's status change wakes.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use uuid::Uuid;

use super::matcher::{IdState, Observation};
use super::source::Bands;
use super::store::IndexEntry;
use crate::clock::SessionTime;
use crate::protocol::{IdentityDisplay, ServerEvent, VoiceprintState};
use crate::sink::EventSink;

#[derive(Debug, Default)]
struct CoreState {
    speakers: HashMap<u32, IdState>,
    entry: Option<Arc<IndexEntry>>,
    announced: Option<VoiceprintState>,
    last_at: SessionTime,
    stopped: bool,
}

/// What the matcher thread and the session's own task share.
#[derive(Debug)]
pub(super) struct SessionCore {
    display: IdentityDisplay,
    sink: EventSink,
    state: Mutex<CoreState>,
}

impl SessionCore {
    pub(super) fn new(display: IdentityDisplay, sink: EventSink) -> Arc<Self> {
        Arc::new(Self {
            display,
            sink,
            state: Mutex::new(CoreState::default()),
        })
    }

    fn lock(&self) -> MutexGuard<'_, CoreState> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The index this session matches against, once it has one and until it stops.
    pub(super) fn entry(&self) -> Option<Arc<IndexEntry>> {
        let state = self.lock();
        state.entry.clone().filter(|_| !state.stopped)
    }

    pub(super) fn set_entry(&self, entry: Arc<IndexEntry>) {
        self.lock().entry = Some(entry);
    }

    pub(super) fn stop(&self) {
        self.lock().stopped = true;
    }

    /// Runs one speaker's tick and emits what it causes.
    pub(super) fn apply(&self, at: SessionTime, speaker: u32, bands: &Bands, obs: &Observation) {
        let mut state = self.lock();
        state.last_at = at;
        let events =
            state
                .speakers
                .entry(speaker)
                .or_default()
                .tick(speaker, bands, self.display, obs);
        for event in events {
            self.sink.emit(event, at);
        }
    }

    /// The user pinned `profile` for `speaker` (or cleared the pin). A profile outside this
    /// session's index is answered with a non-fatal `pin_unknown_profile`.
    pub(super) fn pin(&self, speaker: u32, profile: Option<&str>) {
        let mut state = self.lock();
        let at = state.last_at;
        let Some(text) = profile else {
            state.speakers.entry(speaker).or_default().set_pinned(false);
            return;
        };
        let known = Uuid::parse_str(text)
            .ok()
            .is_some_and(|p| state.entry.as_ref().is_some_and(|e| e.read().is_live(&p)));
        if known {
            state.speakers.entry(speaker).or_default().set_pinned(true);
        } else {
            self.sink.emit(
                ServerEvent::Error {
                    code: "pin_unknown_profile".to_owned(),
                    message: "the profile is not in this session's voiceprint index".to_owned(),
                    fatal: false,
                },
                at,
            );
        }
    }

    /// Brings the screen in line with `entry`: withdraws a profile that is no longer held (or
    /// every identity when the index is gone), and tells the client when the index's state
    /// changed.
    pub(super) fn reconcile(&self, entry: &IndexEntry) {
        let status = entry.status();
        let index = entry.read();
        let mut state = self.lock();
        let at = state.last_at;
        let mut events = Vec::new();
        for (&speaker, id) in &mut state.speakers {
            let event = if status.state == VoiceprintState::Off {
                id.index_lost(speaker)
            } else {
                id.shown_profile()
                    .filter(|p| !index.is_live(p))
                    .and_then(|p| id.profile_gone(speaker, &p))
            };
            events.extend(event);
        }
        if state.announced != Some(status.state) {
            state.announced = Some(status.state);
            events.push(ServerEvent::Voiceprints {
                state: status.state,
                profiles: status.profiles,
            });
        }
        for event in events {
            self.sink.emit(event, at);
        }
    }

    /// The session cannot use voiceprints at all.
    pub(super) fn announce_off(&self) {
        let mut state = self.lock();
        let at = state.last_at;
        state.announced = Some(VoiceprintState::Off);
        self.sink.emit(
            ServerEvent::Voiceprints {
                state: VoiceprintState::Off,
                profiles: 0,
            },
            at,
        );
    }
}
