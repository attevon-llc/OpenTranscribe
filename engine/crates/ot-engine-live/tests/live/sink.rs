//! The outbound event channel: partials dropped oldest first, no final ever lost.

use std::time::Instant;

use ot_engine_live::clock::SessionTime;
use ot_engine_live::protocol::ServerEvent;
use ot_engine_live::sink::{CAPACITY, Emitted, EventSink, HARD_LIMIT};

fn partial(utt: u64) -> ServerEvent {
    ServerEvent::Partial {
        utt,
        rev: 0,
        text: String::new(),
        words: vec![],
    }
}

fn fin(utt: u64) -> ServerEvent {
    ServerEvent::Final {
        utt,
        idx: 0,
        words: vec![],
        speaker: None,
        eou: false,
    }
}

#[test]
fn with_the_channel_full_partials_go_oldest_first_and_no_final_is_lost() {
    let sink = EventSink::new();
    let t = SessionTime::default();
    let now = Instant::now();
    for u in 0..CAPACITY as u64 / 2 {
        sink.emit_at(partial(u), t, now);
        sink.emit_at(fin(u), t, now);
    }
    // Full: a final evicts the oldest partial (utt 0), a new partial evicts the next (utt 1).
    assert_eq!(sink.emit_at(fin(1000), t, now), Emitted::Queued);
    assert_eq!(sink.emit_at(partial(1001), t, now), Emitted::Queued);
    assert_eq!(sink.partials_dropped(), 2);
    assert_eq!(sink.stalled().0, None);
    let frames = sink.drain();
    assert_eq!(frames.len(), CAPACITY);
    let partials: Vec<u64> = frames
        .iter()
        .filter_map(|f| match f.event {
            ServerEvent::Partial { utt, .. } => Some(utt),
            _ => None,
        })
        .collect();
    assert_eq!(partials.first(), Some(&2));
    let finals = frames
        .iter()
        .filter(|f| matches!(f.event, ServerEvent::Final { .. }))
        .count();
    assert_eq!(finals, CAPACITY / 2 + 1);
    assert!(frames.windows(2).all(|w| w[0].seq < w[1].seq));
}

#[test]
fn finals_queue_past_the_bound_and_mark_the_stall() {
    let sink = EventSink::new();
    let t = SessionTime::default();
    let now = Instant::now();
    for u in 0..CAPACITY as u64 {
        sink.emit_at(fin(u), t, now);
    }
    assert_eq!(sink.emit_at(partial(0), t, now), Emitted::DroppedPartial);
    assert_eq!(sink.emit_at(fin(9999), t, now), Emitted::Queued);
    assert_eq!(sink.stalled(), (Some(now), false));
    for u in 0..HARD_LIMIT as u64 {
        sink.emit_at(fin(u), t, now);
    }
    assert!(sink.stalled().1);
    sink.close();
    assert_eq!(sink.emit_at(fin(1), t, now), Emitted::Closed);
}
