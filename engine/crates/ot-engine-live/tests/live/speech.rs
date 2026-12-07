//! `EndpointSpeech` on a scripted model: the endpointer's starts and ends as the re-decode
//! loop receives them.

use std::time::Instant;

use ot_engine_live::asr::redecode::SpeechSource;
use ot_engine_live::asr::speech::EndpointSpeech;
use ot_engine_live::asr::window::SpeechPoll;
use ot_engine_live::clock::SessionTime;
use ot_engine_live::ring::PcmRing;
use ot_engine_vad::endpoint::{EndpointConfig, VadIterParams};
use ot_engine_vad::testing::ScriptedVad;

const FRAME: usize = 512;

/// The re-decode engines' silences: 600 ms to end speech, and rule 2 equal to it.
fn config(rule3_s: f32) -> EndpointConfig {
    EndpointConfig {
        vad: VadIterParams {
            threshold: 0.5,
            neg_threshold: Some(0.35),
            min_silence_ms: 600,
            speech_pad_ms: 30,
        },
        rule1_silence_s: 2.4,
        rule2_silence_s: 0.6,
        rule3_max_utterance_s: rule3_s,
        preroll_s: 1.0,
    }
}

fn script(parts: &[(usize, f32)]) -> Vec<f32> {
    parts
        .iter()
        .flat_map(|(n, p)| std::iter::repeat_n(*p, *n))
        .collect()
}

fn source(probs: Vec<f32>, rule3_s: f32) -> EndpointSpeech<ScriptedVad> {
    EndpointSpeech::new(ScriptedVad::new(probs), &config(rule3_s)).unwrap()
}

fn ring_with(frames: usize, capacity: usize) -> PcmRing {
    let ring = PcmRing::new(capacity);
    ring.write(0, &vec![0; frames * FRAME], Instant::now())
        .unwrap();
    ring
}

#[test]
fn speech_starts_padded_back_and_ends_after_the_silence() {
    let mut s = source(script(&[(20, 0.0), (40, 0.9), (60, 0.0)]), 20.0);
    let ring = ring_with(120, 120 * FRAME);
    let poll = s.poll(&ring, SessionTime(120 * FRAME as u64));
    // Silero's iterator: the frame that crossed the threshold ends at 21 frames; the start is
    // one window and the 30 ms pad (480 samples) before that.
    assert_eq!(poll.started_at, Some(SessionTime(20 * 512 - 480)));
    let end = poll.ended_at.expect("the speech ended").0;
    assert!((40 * 512..=62 * 512).contains(&(end as usize)), "{end}");
    assert!(end > poll.started_at.unwrap().0);
}

#[test]
fn nothing_is_reported_while_the_model_hears_silence() {
    let mut s = source(vec![0.0; 200], 20.0);
    let ring = ring_with(200, 200 * FRAME);
    assert_eq!(s.poll(&ring, SessionTime(0)), SpeechPoll::default());
}

#[test]
fn a_second_utterance_in_the_same_audio_waits_for_the_next_poll() {
    // Two bursts, each ended by a long silence, and all of it arrives at once.
    let probs = script(&[(10, 0.9), (40, 0.0), (10, 0.9), (40, 0.0)]);
    let mut s = source(probs, 20.0);
    let ring = ring_with(100, 100 * FRAME);
    let first = s.poll(&ring, SessionTime(100 * FRAME as u64));
    let second = s.poll(&ring, SessionTime(100 * FRAME as u64));
    assert!(
        first.started_at.is_some() && first.ended_at.is_some(),
        "{first:?}"
    );
    assert!(
        second.started_at.is_some() && second.ended_at.is_some(),
        "{second:?}"
    );
    assert!(
        second.started_at.unwrap().0 > first.ended_at.unwrap().0,
        "the second utterance follows the first"
    );
}

#[test]
fn rule_three_cuts_a_long_utterance_into_an_end_and_a_new_start_at_one_sample() {
    // 3.2 s of speech with a 1 s cap, fed two frames at a time as a live session would.
    let mut s = source(vec![0.9; 100], 1.0);
    let ring = PcmRing::new(100 * FRAME);
    let mut cuts = Vec::new();
    let mut first_start = None;
    for step in 0..50_usize {
        ring.write(
            (step * 2 * FRAME) as u64,
            &vec![0; 2 * FRAME],
            Instant::now(),
        )
        .unwrap();
        let poll = s.poll(&ring, SessionTime(((step + 1) * 2 * FRAME) as u64));
        if let (Some(start), Some(end)) = (poll.started_at, poll.ended_at) {
            assert_eq!(start, end, "a cut ends and begins at the same sample");
            cuts.push(end.0);
        } else if poll.started_at.is_some() && first_start.is_none() {
            first_start = poll.started_at;
        }
    }
    assert!(first_start.is_some(), "the speech began");
    assert!(
        cuts.len() >= 2,
        "3.2 s at a 1 s cap is cut at least twice: {cuts:?}"
    );
    assert!(
        cuts.windows(2).all(|w| w[1] - w[0] >= 14_000),
        "about a second apart: {cuts:?}"
    );
}

#[test]
fn audio_the_ring_overwrote_ends_the_open_utterance_and_restarts_after_the_gap() {
    // A ring of 8 frames; speech is open when the reader falls 20 frames behind.
    let mut s = source(vec![0.9; 200], 20.0);
    let ring = PcmRing::new(8 * FRAME);
    ring.write(0, &vec![0; 4 * FRAME], Instant::now()).unwrap();
    let open = s.poll(&ring, SessionTime(4 * FRAME as u64));
    assert!(open.started_at.is_some() && open.ended_at.is_none());
    ring.write((4 * FRAME) as u64, &vec![0; 20 * FRAME], Instant::now())
        .unwrap();
    let after = s.poll(&ring, SessionTime(24 * FRAME as u64));
    let end = after.ended_at.expect("the gap ends the open utterance");
    assert_eq!(end.0, (4 * FRAME) as u64, "where the unread audio began");
    let start = after.started_at.expect("speech continues after the gap");
    assert!(start.0 > end.0, "the new utterance starts after the gap");
    assert!(
        start.0 >= (16 * FRAME) as u64,
        "in audio the ring still held"
    );
}
