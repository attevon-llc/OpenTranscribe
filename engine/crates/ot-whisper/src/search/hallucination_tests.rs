use super::*;

fn word(text: &str, start: f64, end: f64, probability: f64) -> Word {
    Word {
        word: text.to_owned(),
        start,
        end,
        probability,
    }
}

/// Three confident half-second words from `start`.
fn speech(start: f64) -> WordSegment {
    WordSegment {
        start,
        end: start + 1.5,
        words: (0..3)
            .map(|i| {
                let s = start + f64::from(i) * 0.5;
                word(" ok", s, s + 0.5, 0.9)
            })
            .collect(),
    }
}

/// Two improbable, very short words: an anomaly.
fn invented(start: f64) -> WordSegment {
    WordSegment {
        start,
        end: start + 0.1,
        words: vec![
            word(" Thank", start, start + 0.05, 0.05),
            word(" you", start + 0.05, start + 0.1, 0.05),
        ],
    }
}

fn ctx() -> SeekContext {
    SeekContext {
        window_seek: 1000,
        split_seek: 4000,
        single_timestamp_ending: true,
        time_offset: 10.0,
        segment_duration: 30.0,
        window_end_time: 40.0,
        last_speech_timestamp: 9.0,
        content_duration: 100.0,
        content_frames: 10_000,
    }
}

#[test]
fn anomaly_scores_improbable_short_and_long_words() {
    assert!(is_segment_anomaly(Some(&invented(0.0))));
    assert!(!is_segment_anomaly(Some(&speech(0.0))));
    assert!(!is_segment_anomaly(None));
    let long = WordSegment {
        start: 0.0,
        end: 6.0,
        words: vec![word(" uh", 0.0, 6.0, 0.9)],
    };
    assert!(is_segment_anomaly(Some(&long)));
}

#[test]
fn punctuation_is_matched_as_a_substring_and_an_all_punctuation_segment_is_an_anomaly() {
    // "?" and "" are substrings of the punctuation string; " the" is not.
    let only_punctuation = WordSegment {
        start: 0.0,
        end: 1.0,
        words: vec![word("?", 0.0, 0.5, 0.9), word("", 0.5, 1.0, 0.9)],
    };
    assert!(is_segment_anomaly(Some(&only_punctuation)));
}

#[test]
fn a_leading_hallucination_after_silence_skips_the_window_to_it() {
    let outcome = apply(&[invented(14.125), speech(20.0)], &ctx(), 2.0);
    // gap 4.125 s → round(412.5) = 412 (half to even), from the window's own seek.
    assert_eq!(
        outcome,
        Outcome {
            keep: 0,
            seek: 1412,
            skipped: true
        }
    );
}

#[test]
fn a_hallucination_between_silences_is_cut_and_decoding_resumes_at_it() {
    let segments = [speech(10.0), invented(20.0), speech(30.0)];
    let outcome = apply(&segments, &ctx(), 2.0);
    assert_eq!(
        outcome,
        Outcome {
            keep: 1,
            seek: 2000,
            skipped: false
        }
    );
}

#[test]
fn a_hallucination_near_the_end_of_the_audio_ends_decoding() {
    let near_end = SeekContext {
        content_duration: 21.0,
        ..ctx()
    };
    let outcome = apply(&[speech(10.0), invented(20.0)], &near_end, 2.0);
    assert_eq!(outcome.seek, 10_000);
    assert_eq!(outcome.keep, 1);
}

#[test]
fn clean_windows_keep_everything_and_seek_to_the_last_word_unless_single_ending() {
    let segments = [speech(10.0), speech(12.0)];
    assert_eq!(apply(&segments, &ctx(), 2.0).seek, 4000);
    let unfinished = SeekContext {
        single_timestamp_ending: false,
        ..ctx()
    };
    let outcome = apply(&segments, &unfinished, 2.0);
    assert_eq!(outcome.keep, 2);
    assert_eq!(outcome.seek, 1350);
}

#[test]
fn only_the_first_eight_words_are_scored() {
    let mut words: Vec<Word> = (0..8)
        .map(|i| word(" ok", f64::from(i), f64::from(i) + 0.5, 0.9))
        .collect();
    words.extend((8..13).map(|i| word(" uh", f64::from(i), f64::from(i) + 0.5, 0.05)));
    let segment = WordSegment {
        start: 0.0,
        end: 13.0,
        words,
    };
    assert!(!is_segment_anomaly(Some(&segment)));
}
