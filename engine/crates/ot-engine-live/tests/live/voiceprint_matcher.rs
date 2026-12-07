//! Who is talking: hold ticks, hysteresis, margin, and what `idp` decides.

use ot_engine_live::protocol::{Band, IdentityDisplay, ServerEvent, WithdrawReason};
use ot_engine_live::voiceprint::index::{Hit, Top2};
use ot_engine_live::voiceprint::matcher::{IdState, Observation};

use super::voiceprint_common::{bands, uuid};

const SPEAKER: u32 = 3;

fn obs(first: f32, second: Option<f32>, evidence_s: f32) -> Observation {
    Observation {
        top: Top2 {
            first: Some(Hit {
                profile: uuid(1),
                score: first,
            }),
            second: second.map(|score| Hit {
                profile: uuid(2),
                score,
            }),
        },
        evidence_s,
    }
}

fn tick(state: &mut IdState, display: IdentityDisplay, o: &Observation) -> Vec<ServerEvent> {
    state.tick(SPEAKER, &bands(), display, o)
}

fn suggestion_band(events: &[ServerEvent]) -> Option<Band> {
    match events {
        [ServerEvent::SpeakerSuggestion { band, .. }] => Some(*band),
        _ => None,
    }
}

#[test]
fn three_consecutive_ticks_are_needed_to_show() {
    let mut s = IdState::default();
    let strong = obs(0.7, Some(0.3), 4.0);
    assert!(tick(&mut s, IdentityDisplay::SuggestionOnly, &strong).is_empty());
    assert!(tick(&mut s, IdentityDisplay::SuggestionOnly, &strong).is_empty());
    let shown = tick(&mut s, IdentityDisplay::SuggestionOnly, &strong);
    assert_eq!(suggestion_band(&shown), Some(Band::Medium));
    assert!(tick(&mut s, IdentityDisplay::SuggestionOnly, &strong).is_empty());
}

#[test]
fn a_tick_that_does_not_qualify_restarts_the_count() {
    let mut s = IdState::default();
    let strong = obs(0.7, Some(0.3), 4.0);
    let weak = obs(0.4, Some(0.3), 4.0);
    for o in [&strong, &strong, &weak, &strong, &strong] {
        assert!(tick(&mut s, IdentityDisplay::SuggestionOnly, o).is_empty());
    }
    assert!(!tick(&mut s, IdentityDisplay::SuggestionOnly, &strong).is_empty());
}

#[test]
fn a_margin_that_is_too_small_shows_nothing() {
    let mut s = IdState::default();
    let close = obs(0.9, Some(0.85), 4.0);
    for _ in 0..6 {
        assert!(tick(&mut s, IdentityDisplay::SuggestionOnly, &close).is_empty());
    }
}

#[test]
fn too_little_speech_shows_nothing() {
    let mut s = IdState::default();
    let short = obs(0.9, Some(0.1), 0.4);
    for _ in 0..6 {
        assert!(tick(&mut s, IdentityDisplay::SuggestionOnly, &short).is_empty());
    }
}

#[test]
fn high_under_suggestion_only_is_a_suggestion_never_an_identity() {
    let mut s = IdState::default();
    let high = obs(0.9, Some(0.2), 4.0);
    let mut shown = Vec::new();
    for _ in 0..3 {
        shown = tick(&mut s, IdentityDisplay::SuggestionOnly, &high);
    }
    assert_eq!(suggestion_band(&shown), Some(Band::High));
}

#[test]
fn high_under_name_unconfirmed_is_an_unconfirmed_identity_and_medium_stays_a_suggestion() {
    let mut s = IdState::default();
    let high = obs(0.9, Some(0.2), 4.0);
    let mut shown = Vec::new();
    for _ in 0..3 {
        shown = tick(&mut s, IdentityDisplay::NameUnconfirmed, &high);
    }
    match shown.as_slice() {
        [
            ServerEvent::SpeakerIdentity {
                speaker,
                profile_uuid,
                unconfirmed,
                ..
            },
        ] => {
            assert_eq!(*speaker, SPEAKER);
            assert_eq!(profile_uuid, &uuid(1).to_string());
            assert!(*unconfirmed);
        }
        other => panic!("{other:?}"),
    }

    let mut s = IdState::default();
    let medium = obs(0.7, Some(0.2), 4.0);
    let mut shown = Vec::new();
    for _ in 0..3 {
        shown = tick(&mut s, IdentityDisplay::NameUnconfirmed, &medium);
    }
    assert_eq!(suggestion_band(&shown), Some(Band::Medium));
}

#[test]
fn a_dip_below_the_band_minus_hysteresis_keeps_the_identity_for_two_ticks_and_withdraws_on_the_third()
 {
    let mut s = IdState::default();
    let strong = obs(0.7, Some(0.2), 4.0);
    for _ in 0..3 {
        tick(&mut s, IdentityDisplay::SuggestionOnly, &strong);
    }
    // MEDIUM floor 0.6, hysteresis 0.05: 0.54 is below, 0.56 is inside.
    let dip = obs(0.54, Some(0.2), 4.0);
    assert!(tick(&mut s, IdentityDisplay::SuggestionOnly, &dip).is_empty());
    assert!(tick(&mut s, IdentityDisplay::SuggestionOnly, &dip).is_empty());
    let out = tick(&mut s, IdentityDisplay::SuggestionOnly, &dip);
    assert!(matches!(
        out.as_slice(),
        [ServerEvent::SpeakerIdentityWithdrawn {
            reason: WithdrawReason::Hysteresis,
            ..
        }]
    ));
    assert_eq!(s.shown_profile(), None);
}

#[test]
fn a_recovery_inside_the_hysteresis_resets_the_dip() {
    let mut s = IdState::default();
    let strong = obs(0.7, Some(0.2), 4.0);
    for _ in 0..3 {
        tick(&mut s, IdentityDisplay::SuggestionOnly, &strong);
    }
    let dip = obs(0.54, Some(0.2), 4.0);
    let inside = obs(0.56, Some(0.2), 4.0);
    for o in [&dip, &dip, &inside, &dip, &dip] {
        assert!(tick(&mut s, IdentityDisplay::SuggestionOnly, o).is_empty());
    }
    assert_eq!(s.shown_profile(), Some(uuid(1)));
}

#[test]
fn a_shown_profile_outside_the_top_two_counts_as_below() {
    let mut s = IdState::default();
    let strong = obs(0.7, Some(0.2), 4.0);
    for _ in 0..3 {
        tick(&mut s, IdentityDisplay::SuggestionOnly, &strong);
    }
    let someone_else = Observation {
        top: Top2 {
            first: Some(Hit {
                profile: uuid(8),
                score: 0.95,
            }),
            second: Some(Hit {
                profile: uuid(9),
                score: 0.2,
            }),
        },
        evidence_s: 4.0,
    };
    let mut withdrawn = false;
    for _ in 0..3 {
        withdrawn |= tick(&mut s, IdentityDisplay::SuggestionOnly, &someone_else)
            .iter()
            .any(|e| matches!(e, ServerEvent::SpeakerIdentityWithdrawn { .. }));
    }
    assert!(withdrawn);
}

#[test]
fn a_deleted_profile_is_withdrawn_at_once_with_its_own_reason() {
    let mut s = IdState::default();
    let strong = obs(0.7, Some(0.2), 4.0);
    for _ in 0..3 {
        tick(&mut s, IdentityDisplay::SuggestionOnly, &strong);
    }
    assert_eq!(s.profile_gone(SPEAKER, &uuid(2)), None);
    assert!(matches!(
        s.profile_gone(SPEAKER, &uuid(1)),
        Some(ServerEvent::SpeakerIdentityWithdrawn {
            reason: WithdrawReason::ProfileDeleted,
            ..
        })
    ));
    assert_eq!(s.shown_profile(), None);
}

#[test]
fn a_lost_index_withdraws_what_is_shown() {
    let mut s = IdState::default();
    assert_eq!(s.index_lost(SPEAKER), None);
    let strong = obs(0.7, Some(0.2), 4.0);
    for _ in 0..3 {
        tick(&mut s, IdentityDisplay::SuggestionOnly, &strong);
    }
    assert!(matches!(
        s.index_lost(SPEAKER),
        Some(ServerEvent::SpeakerIdentityWithdrawn {
            reason: WithdrawReason::IndexStale,
            ..
        })
    ));
}

#[test]
fn a_pinned_speaker_gets_no_further_events_until_it_is_cleared() {
    let mut s = IdState::default();
    s.set_pinned(true);
    let strong = obs(0.9, Some(0.1), 4.0);
    for _ in 0..6 {
        assert!(tick(&mut s, IdentityDisplay::NameUnconfirmed, &strong).is_empty());
    }
    s.set_pinned(false);
    let mut shown = Vec::new();
    for _ in 0..3 {
        shown = tick(&mut s, IdentityDisplay::NameUnconfirmed, &strong);
    }
    assert!(!shown.is_empty());
}

#[test]
fn a_changed_top_profile_withdraws_the_old_one_and_suggests_the_new() {
    let mut s = IdState::default();
    let first = obs(0.7, Some(0.2), 4.0);
    for _ in 0..3 {
        tick(&mut s, IdentityDisplay::SuggestionOnly, &first);
    }
    let other = Observation {
        top: Top2 {
            first: Some(Hit {
                profile: uuid(5),
                score: 0.75,
            }),
            second: Some(Hit {
                profile: uuid(1),
                score: 0.2,
            }),
        },
        evidence_s: 4.0,
    };
    let mut out = Vec::new();
    for _ in 0..3 {
        out = tick(&mut s, IdentityDisplay::SuggestionOnly, &other);
    }
    assert!(matches!(
        out.as_slice(),
        [
            ServerEvent::SpeakerIdentityWithdrawn { .. },
            ServerEvent::SpeakerSuggestion { .. }
        ]
    ));
    assert_eq!(s.shown_profile(), Some(uuid(5)));
}
