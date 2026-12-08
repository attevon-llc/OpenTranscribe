//! Speaker numbers and turn events, on ticks written out by hand.

use ot_diart::{LabelEvent, Labeller, Piece, Segment, TickOutput};

fn tick(region: (f64, f64), pieces: &[(usize, f64, f64)]) -> TickOutput {
    TickOutput {
        region: Segment {
            start: region.0,
            end: region.1,
        },
        resolution: 0.1,
        pieces: pieces
            .iter()
            .map(|&(speaker, start, end)| Piece {
                speaker,
                start,
                end,
            })
            .collect(),
    }
}

fn speaker(speaker: u32, first_heard: f64) -> LabelEvent {
    LabelEvent::Speaker {
        speaker,
        first_heard,
    }
}

fn turn(start: f64, end: f64, speaker: u32, provisional: bool) -> LabelEvent {
    LabelEvent::Turn {
        start,
        end,
        speaker,
        provisional,
    }
}

#[test]
fn numbers_follow_first_appearance_not_centre_order() {
    let mut labels = Labeller::new();
    // Centre 7 is heard at 0.2, centre 3 at 0.5: they are speakers 1 and 2. Centre 7's piece
    // reaches the region end, so its turn is provisional; centre 3's ended inside.
    let events = labels.ingest(&tick((0.0, 1.0), &[(3, 0.5, 0.8), (7, 0.2, 1.05)]));
    assert_eq!(
        events,
        vec![
            speaker(1, 0.2),
            turn(0.2, 1.05, 1, true),
            speaker(2, 0.5),
            turn(0.5, 0.8, 2, false),
        ]
    );
    assert_eq!(
        (labels.number(7), labels.number(3), labels.number(5)),
        (Some(1), Some(2), None)
    );
}

#[test]
fn a_continuing_turn_is_extended_then_confirmed() {
    let mut labels = Labeller::new();
    labels.ingest(&tick((0.0, 1.0), &[(7, 0.2, 1.05)]));
    let more = labels.ingest(&tick((1.0, 2.0), &[(7, 1.05, 1.5)]));
    assert_eq!(
        more,
        vec![turn(0.2, 1.5, 1, false)],
        "no second `speaker`, the turn is merged"
    );
}

#[test]
fn a_number_is_never_reused_by_another_centre() {
    let mut labels = Labeller::new();
    labels.ingest(&tick((0.0, 1.0), &[(7, 0.2, 0.4)]));
    labels.ingest(&tick((1.0, 2.0), &[(3, 1.2, 1.4)]));
    // Centre 7 fell silent long ago; a new centre gets 3, not 1.
    let events = labels.ingest(&tick((2.0, 3.0), &[(5, 2.2, 2.4), (7, 2.5, 2.7)]));
    assert_eq!(events[0], speaker(3, 2.2));
    assert_eq!(labels.number(7), Some(1));
}

#[test]
fn an_open_turn_that_is_not_continued_is_confirmed_at_its_last_end() {
    let mut labels = Labeller::new();
    labels.ingest(&tick((0.0, 1.0), &[(7, 0.2, 1.05)]));
    let events = labels.ingest(&tick((1.0, 2.0), &[]));
    assert_eq!(events, vec![turn(0.2, 1.05, 1, false)]);
    assert!(labels.finish().is_empty());
}

#[test]
fn a_gap_wider_than_a_frame_starts_a_new_turn() {
    let mut labels = Labeller::new();
    labels.ingest(&tick((0.0, 1.0), &[(7, 0.2, 1.05)]));
    let events = labels.ingest(&tick((1.0, 2.0), &[(7, 1.5, 1.8)]));
    assert_eq!(
        events,
        vec![turn(0.2, 1.05, 1, false), turn(1.5, 1.8, 1, false)]
    );
}

#[test]
fn finishing_confirms_what_is_still_open() {
    let mut labels = Labeller::new();
    labels.ingest(&tick((0.0, 1.0), &[(7, 0.2, 1.05), (3, 0.3, 1.05)]));
    assert_eq!(
        labels.finish(),
        vec![turn(0.2, 1.05, 1, false), turn(0.3, 1.05, 2, false)]
    );
}

#[test]
fn a_relabel_gives_every_centre_of_the_old_number_the_new_one_and_joins_open_turns() {
    let mut labels = Labeller::new();
    labels.ingest(&tick((0.0, 1.0), &[(7, 0.2, 1.05), (3, 0.5, 1.05)]));
    assert!(labels.relabel(2, 1));
    assert_eq!((labels.number(7), labels.number(3)), (Some(1), Some(1)));
    assert_eq!(labels.centers_of(1), vec![3, 7]);
    assert!(labels.centers_of(2).is_empty());
    // The two open turns are one now, from the earlier start; it keeps growing as speaker 1.
    let events = labels.ingest(&tick((1.0, 2.0), &[(3, 1.05, 1.5)]));
    assert_eq!(events, vec![turn(0.2, 1.5, 1, false)]);
}

#[test]
fn a_relabel_of_an_unknown_or_the_same_number_changes_nothing() {
    let mut labels = Labeller::new();
    labels.ingest(&tick((0.0, 1.0), &[(7, 0.2, 0.4)]));
    assert!(!labels.relabel(2, 1));
    assert!(!labels.relabel(1, 2));
    assert!(!labels.relabel(1, 1));
    assert_eq!(labels.number(7), Some(1));
}

#[test]
fn numbers_after_a_relabel_still_count_up_and_the_old_one_is_not_reused() {
    let mut labels = Labeller::new();
    labels.ingest(&tick((0.0, 1.0), &[(7, 0.2, 0.4), (3, 0.5, 0.7)]));
    assert!(labels.relabel(2, 1));
    let events = labels.ingest(&tick((1.0, 2.0), &[(5, 1.2, 1.4)]));
    assert_eq!(events[0], speaker(3, 1.2));
}

#[test]
fn two_centres_of_one_number_in_one_tick_never_shorten_its_turn() {
    let mut labels = Labeller::new();
    labels.ingest(&tick((0.0, 1.0), &[(7, 0.2, 0.4), (3, 0.5, 0.7)]));
    assert!(labels.relabel(2, 1));
    // Both centres still sound in the tick after the merge, the shorter piece inside the longer
    // one: the turn keeps the later end and stays open, it is not cut back and confirmed.
    let events = labels.ingest(&tick((1.0, 1.9), &[(7, 1.1, 1.9), (3, 1.2, 1.5)]));
    assert_eq!(
        events,
        vec![turn(1.1, 1.9, 1, true), turn(1.1, 1.9, 1, true)]
    );
}
