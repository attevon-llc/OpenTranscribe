//! A session through the matcher: load, who-is-talking, deletion, pause, pins, stop.

use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::clock::SessionTime;
use ot_engine_live::parts::{IdSession, IdSessionCfg, IdentityMatcher, SpeakerCentroid};
use ot_engine_live::protocol::{
    Band, IdentityDisplay, ServerEvent, VoiceprintState, WithdrawReason,
};
use ot_engine_live::sink::EventSink;
use ot_engine_live::voiceprint::VoiceprintMatcher;
use ot_engine_live::voiceprint::store::IndexStore;
use ot_engine_live::voiceprint::sync::IndexSync;

use super::voiceprint_common::{Call, FakeControl, rows, settings, unit, uuid};

const OWNER: &str = "ownerhmac";

struct Rig {
    sync: Arc<IndexSync>,
    store: Arc<IndexStore>,
    control: Arc<FakeControl>,
    matcher: VoiceprintMatcher,
    sink: EventSink,
    seen: Vec<ServerEvent>,
}

impl Rig {
    fn new() -> Self {
        let metrics = Arc::new(EngineMetrics::default());
        let store = IndexStore::new(settings().store, Arc::clone(&metrics));
        let control = Arc::new(FakeControl::new(&format!("{OWNER}:-"), rows(6)));
        let sync = IndexSync::new(
            Arc::clone(&store),
            Arc::clone(&control) as _,
            settings(),
            Arc::clone(&metrics),
        );
        let matcher = VoiceprintMatcher::new(
            Arc::clone(&sync),
            metrics,
            tokio::runtime::Handle::current(),
        )
        .unwrap();
        Self {
            sync,
            store,
            control,
            matcher,
            sink: EventSink::new(),
            seen: Vec::new(),
        }
    }

    fn open(&self, display: IdentityDisplay) -> Box<dyn IdSession> {
        self.matcher
            .open(&IdSessionCfg {
                session_token: "tok".to_owned(),
                owner: OWNER.to_owned(),
                identity_display: display,
                sink: self.sink.clone(),
            })
            .unwrap()
    }

    /// Waits (real time: the matcher has its own thread) for an event `want` accepts.
    async fn wait(&mut self, want: impl Fn(&ServerEvent) -> bool) -> ServerEvent {
        for _ in 0..1000 {
            self.seen
                .extend(self.sink.drain().into_iter().map(|f| f.event));
            if let Some(i) = self.seen.iter().position(&want) {
                return self.seen.remove(i);
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        panic!("no such event; saw {:?}", self.seen);
    }

    async fn quiet(&mut self) -> Vec<ServerEvent> {
        tokio::time::sleep(Duration::from_millis(150)).await;
        self.seen
            .extend(self.sink.drain().into_iter().map(|f| f.event));
        std::mem::take(&mut self.seen)
    }
}

fn is_state(state: VoiceprintState) -> impl Fn(&ServerEvent) -> bool {
    move |e| matches!(e, ServerEvent::Voiceprints { state: s, .. } if *s == state)
}

fn speaking(profile_seed: u64) -> Vec<SpeakerCentroid> {
    // A running sum, not a unit vector: the matcher normalises.
    vec![SpeakerCentroid {
        speaker: 1,
        sum: unit(profile_seed).iter().map(|x| x * 11.0).collect(),
        evidence_s: 5.0,
    }]
}

async fn feed(session: &mut dyn IdSession, ticks: u64, seed: u64) {
    for t in 0..ticks {
        session.on_centroids(SessionTime::from_seconds(t as f64), &speaking(seed));
        tokio::time::sleep(Duration::from_millis(5)).await;
    }
}

#[tokio::test]
async fn the_index_loads_in_the_background_and_the_session_announces_ready() {
    let mut rig = Rig::new();
    let _session = rig.open(IdentityDisplay::SuggestionOnly);
    let ready = rig.wait(is_state(VoiceprintState::Ready)).await;
    assert!(matches!(
        ready,
        ServerEvent::Voiceprints { profiles: 6, .. }
    ));
}

#[tokio::test]
async fn a_known_voice_is_suggested_after_three_ticks_and_never_applied() {
    let mut rig = Rig::new();
    let mut session = rig.open(IdentityDisplay::SuggestionOnly);
    rig.wait(is_state(VoiceprintState::Ready)).await;

    feed(session.as_mut(), 3, 102).await;

    let shown = rig
        .wait(|e| matches!(e, ServerEvent::SpeakerSuggestion { .. }))
        .await;
    match shown {
        ServerEvent::SpeakerSuggestion {
            speaker,
            profile_uuid,
            confidence,
            band,
            ..
        } => {
            assert_eq!(speaker, 1);
            assert_eq!(profile_uuid, uuid(2).to_string());
            assert_eq!(band, Band::High);
            assert!(
                (confidence - 1.0).abs() < 1e-3,
                "raw cosine, got {confidence}"
            );
        }
        other => panic!("{other:?}"),
    }
    assert!(
        rig.quiet()
            .await
            .iter()
            .all(|e| !matches!(e, ServerEvent::SpeakerIdentity { .. }))
    );
}

#[tokio::test]
async fn a_delete_event_withdraws_the_shown_profile_with_no_call_to_the_api() {
    let mut rig = Rig::new();
    let mut session = rig.open(IdentityDisplay::SuggestionOnly);
    rig.wait(is_state(VoiceprintState::Ready)).await;
    feed(session.as_mut(), 3, 102).await;
    rig.wait(|e| matches!(e, ServerEvent::SpeakerSuggestion { .. }))
        .await;
    let calls = rig.control.calls().len();

    rig.sync.apply_delete(&uuid(2), None);

    let gone = rig
        .wait(|e| matches!(e, ServerEvent::SpeakerIdentityWithdrawn { .. }))
        .await;
    assert!(matches!(
        gone,
        ServerEvent::SpeakerIdentityWithdrawn {
            reason: WithdrawReason::ProfileDeleted,
            ..
        }
    ));
    assert_eq!(rig.control.calls().len(), calls);

    // And the deleted voice no longer matches: its own centroid suggests nothing.
    feed(session.as_mut(), 6, 102).await;
    assert!(
        rig.quiet()
            .await
            .iter()
            .all(|e| !matches!(e, ServerEvent::SpeakerSuggestion { .. }))
    );
}

#[tokio::test]
async fn matching_pauses_while_the_index_is_unverified_and_resumes_when_it_is_validated() {
    let mut rig = Rig::new();
    let mut session = rig.open(IdentityDisplay::SuggestionOnly);
    rig.wait(is_state(VoiceprintState::Ready)).await;

    rig.store.mark_unverified();
    rig.wait(is_state(VoiceprintState::Paused)).await;
    feed(session.as_mut(), 6, 102).await;
    assert!(
        rig.quiet()
            .await
            .iter()
            .all(|e| !matches!(e, ServerEvent::SpeakerSuggestion { .. }))
    );

    rig.sync.revalidate_all().await;
    rig.wait(is_state(VoiceprintState::Ready)).await;
    feed(session.as_mut(), 3, 102).await;
    rig.wait(|e| matches!(e, ServerEvent::SpeakerSuggestion { .. }))
        .await;
}

#[tokio::test]
async fn a_session_that_may_not_use_voiceprints_runs_without_them() {
    let mut rig = Rig::new();
    rig.control.set_allowed(false);
    let mut session = rig.open(IdentityDisplay::SuggestionOnly);
    let off = rig.wait(is_state(VoiceprintState::Off)).await;
    assert!(matches!(off, ServerEvent::Voiceprints { profiles: 0, .. }));
    feed(session.as_mut(), 4, 102).await;
    assert!(rig.quiet().await.is_empty());
}

#[tokio::test]
async fn a_pin_for_a_profile_outside_the_index_is_a_non_fatal_error() {
    let mut rig = Rig::new();
    let mut session = rig.open(IdentityDisplay::SuggestionOnly);
    rig.wait(is_state(VoiceprintState::Ready)).await;

    session.on_pin(1, Some(&uuid(900).to_string()));

    let err = rig.wait(|e| matches!(e, ServerEvent::Error { .. })).await;
    assert!(matches!(
        err,
        ServerEvent::Error { ref code, fatal: false, .. } if code == "pin_unknown_profile"
    ));
}

#[tokio::test]
async fn a_pinned_speaker_gets_no_further_suggestions() {
    let mut rig = Rig::new();
    let mut session = rig.open(IdentityDisplay::SuggestionOnly);
    rig.wait(is_state(VoiceprintState::Ready)).await;
    session.on_pin(1, Some(&uuid(2).to_string()));
    feed(session.as_mut(), 6, 102).await;
    assert!(
        rig.quiet()
            .await
            .iter()
            .all(|e| !matches!(e, ServerEvent::SpeakerSuggestion { .. }))
    );
}

#[tokio::test]
async fn stopping_the_session_releases_its_index_for_eviction() {
    let mut rig = Rig::new();
    let mut session = rig.open(IdentityDisplay::SuggestionOnly);
    rig.wait(is_state(VoiceprintState::Ready)).await;
    assert!(rig.store.entries().iter().all(|h| h.token.is_some()));

    session.on_stop();
    for _ in 0..200 {
        if rig.store.entries().iter().all(|h| h.token.is_none()) {
            return;
        }
        tokio::time::sleep(Duration::from_millis(5)).await;
    }
    panic!("the lease outlived the session");
}

#[tokio::test]
async fn two_sessions_of_one_owner_load_the_scope_once() {
    let mut rig = Rig::new();
    let _a = rig.open(IdentityDisplay::SuggestionOnly);
    let _b = rig.open(IdentityDisplay::NameUnconfirmed);
    rig.wait(is_state(VoiceprintState::Ready)).await;
    rig.wait(is_state(VoiceprintState::Ready)).await;
    let loads = rig
        .control
        .calls()
        .iter()
        .filter(|c| matches!(c, Call::Centroids(only) if only.is_empty()))
        .count();
    assert_eq!(loads, 1);
}
