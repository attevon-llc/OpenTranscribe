//! `VadIterator` equals Silero's `VADIterator` on the probabilities of
//! `tests/fixtures/live/vad_iter.json` (scripts/bench/live_goldens/gen_vad_iter.py runs the reference).
//!
//! Tolerance: **exact**. Every output is an integer sample index or an event kind, and every
//! comparison inside the iterator is the reference's own (probabilities widened to `f64`, integer
//! sample arithmetic), so there is no rounding to forgive.
//!
//! A second, independent check on real audio: with no padding, the iterator's starts and ends
//! must equal the speech regions `regions()` gives on the Silero v6 probabilities recorded for a
//! real recording (`silero_v6_sample_short.json`, whose `regions()` is itself proven against
//! faster-whisper's `get_speech_timestamps`). Same state machine, two published implementations.

use ot_engine_vad::endpoint::{VadEvent, VadIterParams, VadIterator};
use ot_engine_vad::{RegionParams, VadFrames, regions};
use serde::Deserialize;

const GOLDEN: &str = include_str!("fixtures/live/vad_iter.json");
const RECORDED: &str = include_str!("fixtures/silero_v6_sample_short.json");

/// The part of the recorded faster-whisper fixture this test reads.
#[derive(Deserialize)]
struct Recorded {
    audio_samples: u64,
    probs: Vec<f32>,
}

#[derive(Deserialize)]
struct Golden {
    cases: Vec<Case>,
}

#[derive(Deserialize)]
struct Case {
    name: String,
    params: Params,
    probs: Vec<f32>,
    events: Vec<Event>,
}

#[derive(Deserialize)]
struct Params {
    threshold: f64,
    neg_threshold: Option<f64>,
    min_silence_ms: u32,
    speech_pad_ms: u32,
}

#[derive(Deserialize, PartialEq, Debug)]
struct Event {
    frame: usize,
    kind: String,
    sample: u64,
}

fn replay(case: &Case) -> Vec<Event> {
    let mut it = VadIterator::new(&VadIterParams {
        threshold: case.params.threshold,
        neg_threshold: case.params.neg_threshold,
        min_silence_ms: case.params.min_silence_ms,
        speech_pad_ms: case.params.speech_pad_ms,
    });
    case.probs
        .iter()
        .enumerate()
        .filter_map(|(frame, &p)| {
            it.push(p).map(|e| match e {
                VadEvent::Start(sample) => Event {
                    frame,
                    kind: "start".into(),
                    sample,
                },
                VadEvent::End(sample) => Event {
                    frame,
                    kind: "end".into(),
                    sample,
                },
            })
        })
        .collect()
}

#[test]
fn every_golden_case_matches_the_reference() -> Result<(), serde_json::Error> {
    let golden: Golden = serde_json::from_str(GOLDEN)?;
    assert!(golden.cases.len() >= 14, "the golden lost cases");
    for case in &golden.cases {
        assert_eq!(replay(case), case.events, "case {}", case.name);
    }
    Ok(())
}

#[test]
fn the_golden_has_turns_to_compare() -> Result<(), serde_json::Error> {
    let golden: Golden = serde_json::from_str(GOLDEN)?;
    let events: usize = golden.cases.iter().map(|c| c.events.len()).sum();
    assert!(events > 100, "only {events} events: the cases are vacuous");
    Ok(())
}

#[test]
fn trailing_silence_follows_the_iterators_own_silence() {
    let mut it = VadIterator::new(&VadIterParams {
        min_silence_ms: 320,
        ..VadIterParams::default()
    });
    assert_eq!(it.trailing_silence_samples(), 0);
    it.push(0.01);
    it.push(0.01);
    assert_eq!(
        it.trailing_silence_samples(),
        1024,
        "silence before any speech"
    );
    assert_eq!(it.push(0.9), Some(VadEvent::Start(544)));
    assert!(it.in_speech());
    assert_eq!(it.trailing_silence_samples(), 0);
    it.push(0.01);
    assert_eq!(
        it.trailing_silence_samples(),
        0,
        "silence counts from the end of the first quiet window"
    );
    it.push(0.01);
    assert_eq!(it.trailing_silence_samples(), 512);
    it.push(0.9);
    assert_eq!(it.trailing_silence_samples(), 0, "speech cancels it");
}

#[test]
fn the_iterator_agrees_with_regions_on_real_recorded_probabilities() -> Result<(), serde_json::Error>
{
    let fx: Recorded = serde_json::from_str(RECORDED)?;
    let frames = VadFrames::from_parts(fx.probs.clone(), fx.audio_samples, true);
    let sets = [
        (0.5, None, 100),
        (0.5, None, 320),
        (0.7, Some(0.4), 600),
        (0.3, Some(0.2), 64),
    ];
    let mut compared = 0;
    for (threshold, neg_threshold, min_silence_ms) in sets {
        let mut it = VadIterator::new(&VadIterParams {
            threshold,
            neg_threshold,
            min_silence_ms,
            speech_pad_ms: 0,
        });
        let (mut starts, mut ends) = (Vec::new(), Vec::new());
        for &p in &fx.probs {
            match it.push(p) {
                Some(VadEvent::Start(s)) => starts.push(s),
                Some(VadEvent::End(e)) => ends.push(e),
                None => {}
            }
        }
        let region_params = RegionParams {
            threshold: threshold as f32,
            neg_threshold: neg_threshold.map(|n| n as f32),
            min_speech_ms: 0,
            min_silence_ms,
            speech_pad_ms: 0,
        };
        let mut by_regions = regions(&frames, &region_params);
        // A region still open when the audio ends has no end event; `regions()` closes it there.
        let open_at_end = it.in_speech();
        let want_starts: Vec<u64> = by_regions.iter().map(|r| r.start).collect();
        if open_at_end {
            by_regions.pop();
        }
        let want_ends: Vec<u64> = by_regions.iter().map(|r| r.end).collect();
        assert_eq!(
            starts, want_starts,
            "starts at threshold {threshold}, {min_silence_ms} ms"
        );
        assert_eq!(
            ends, want_ends,
            "ends at threshold {threshold}, {min_silence_ms} ms"
        );
        compared += starts.len();
    }
    assert!(
        compared >= 4,
        "the recording must contain speech to compare"
    );
    Ok(())
}
