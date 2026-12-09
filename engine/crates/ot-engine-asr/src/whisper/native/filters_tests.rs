use super::*;
use crate::whisper::words::TimedWord;

fn word(text: &str, start: f64, end: f64, probability: f64) -> TimedWord {
    TimedWord {
        word: text.to_owned(),
        start,
        end,
        probability,
    }
}

fn segment(words: Vec<TimedWord>) -> Subsegment {
    Subsegment {
        start: words.first().map_or(0.0, |w| w.start),
        end: words.last().map_or(0.0, |w| w.end),
        tokens: Vec::new(),
        words,
    }
}

/// Two improbable, very short words: what Whisper invents over silence ("Thank you").
fn invented(start: f64) -> Subsegment {
    segment(vec![
        word(" Thank", start, start + 0.05, 0.05),
        word(" you", start + 0.05, start + 0.1, 0.05),
    ])
}

/// Four confident words of a third of a second.
fn speech(start: f64) -> Subsegment {
    segment(
        (0..4)
            .map(|i| {
                let s = start + f64::from(i) * 0.35;
                word(" ok", s, s + 0.35, 0.9)
            })
            .collect(),
    )
}

fn at(offset_s: f64, last_speech_s: f64) -> WindowFacts {
    WindowFacts {
        offset_s,
        duration_s: 20.0,
        last_speech_s,
        content_s: 200.0,
    }
}

#[test]
fn invented_words_after_a_long_silence_are_dropped() {
    // Nothing for 6 s, then two words at 5 % probability that last a twentieth of a second each.
    assert!(drops_hallucination(&invented(106.0), &at(100.0, 99.0), 2.0));
}

#[test]
fn invented_words_with_silence_on_both_sides_are_dropped_inside_the_window() {
    // 1.5 s into a 20 s window, 11 s after the last speech: silence either side of it.
    assert!(drops_hallucination(&invented(101.5), &at(100.0, 90.0), 2.0));
}

#[test]
fn confident_speech_is_kept_after_any_silence() {
    assert!(!drops_hallucination(&speech(106.0), &at(100.0, 99.0), 2.0));
}

#[test]
fn invented_words_next_to_speech_are_kept() {
    // The last speech ended 0.1 s before them and they start 2.5 s into the window.
    assert!(!drops_hallucination(
        &invented(102.5),
        &at(100.0, 102.4),
        3.0
    ));
}

#[test]
fn a_segment_without_words_is_not_dropped() {
    assert!(!drops_hallucination(
        &segment(Vec::new()),
        &at(100.0, 99.0),
        2.0
    ));
}
