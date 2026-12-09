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

#[test]
fn crisperwhisper_fillers_are_lower_cased_and_other_text_is_not() {
    let n = WordNormaliser::Crisperwhisper;
    assert_eq!(normalise_text(n, " [UM]"), " [um]");
    assert_eq!(normalise_text(n, "[UH]"), "[uh]");
    assert_eq!(
        normalise_text(n, "I have to [UM] express [UH]. Right"),
        "I have to [um] express [uh]. Right"
    );
    assert_eq!(normalise_text(n, " Code's"), " Code's");
    // A bracket that is not one token is left as written.
    assert_eq!(normalise_text(n, "a [Note b]"), "a [Note b]");
}

#[test]
fn a_model_without_the_normaliser_keeps_its_words_as_written() {
    assert_eq!(normalise_text(WordNormaliser::None, " [UM]"), " [UM]");
}

#[test]
fn a_live_update_s_segments_are_normalised_like_a_batch_window_s() {
    let live = |text: &str| crate::types::Segment {
        text: text.to_owned(),
        start_s: 0.0,
        end_s: 1.0,
        words: text
            .split_inclusive(' ')
            .map(|w| crate::types::Word {
                text: w.to_owned(),
                start_s: 0.0,
                end_s: 1.0,
                probability: 1.0,
            })
            .collect(),
        avg_logprob: None,
        no_speech_prob: None,
    };
    let mut segments = vec![live("so [UM] yes")];
    normalise_segments(WordNormaliser::Crisperwhisper, &mut segments);
    assert_eq!(segments[0].text, "so [um] yes");
    let words: Vec<&str> = segments[0].words.iter().map(|w| w.text.as_str()).collect();
    assert_eq!(words, ["so ", "[um] ", "yes"]);
    let mut kept = vec![live("so [UM] yes")];
    normalise_segments(WordNormaliser::None, &mut kept);
    assert_eq!(kept[0].text, "so [UM] yes");
}
