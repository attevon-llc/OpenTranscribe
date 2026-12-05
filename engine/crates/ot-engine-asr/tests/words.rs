//! Word validation and the calibration step (Wave 2 plan section 4.4).

use ot_engine_asr::{
    AsrError, AsrOptions, Segment, Word, WordError, apply_offset, finish_segments, validate_words,
};

fn word(text: &str, start_s: f64, end_s: f64) -> Word {
    Word {
        text: text.to_owned(),
        start_s,
        end_s,
        probability: 0.8,
    }
}

fn segment(words: Vec<Word>) -> Segment {
    Segment {
        text: words.iter().map(|w| w.text.as_str()).collect(),
        start_s: words.first().map_or(0.0, |w| w.start_s),
        end_s: words.last().map_or(0.0, |w| w.end_s),
        words,
        avg_logprob: None,
        no_speech_prob: None,
    }
}

#[test]
fn validate_words_rejects_unordered_and_out_of_range() {
    let good = vec![
        segment(vec![word(" a", 0.0, 0.4), word(" b", 0.4, 0.9)]),
        segment(vec![word(" c", 9.8, 10.4)]),
    ];
    assert_eq!(validate_words(&good, 10.0), Ok(()));

    let unordered = vec![segment(vec![word(" a", 1.0, 1.4), word(" b", 0.5, 0.9)])];
    assert_eq!(
        validate_words(&unordered, 10.0),
        Err(WordError::Unordered {
            segment: 0,
            word: 1
        })
    );

    for (start, end) in [(-0.1, 0.2), (2.0, 2.0), (3.0, 2.5), (9.0, 10.6)] {
        let bad = vec![segment(vec![word(" x", start, end)])];
        assert!(
            matches!(
                validate_words(&bad, 10.0),
                Err(WordError::OutOfRange {
                    segment: 0,
                    word: 0,
                    ..
                })
            ),
            "{start}..{end}"
        );
    }

    let nan = vec![segment(vec![word(" x", f64::NAN, 1.0)])];
    assert!(matches!(
        validate_words(&nan, 10.0),
        Err(WordError::NotFinite { .. })
    ));

    let mut confident = word(" x", 1.0, 2.0);
    confident.probability = 1.5;
    assert!(matches!(
        validate_words(&[segment(vec![confident])], 10.0),
        Err(WordError::Probability { .. })
    ));
}

#[test]
fn validate_words_requires_words_for_non_empty_text() {
    let mut no_words = segment(Vec::new());
    no_words.text = " hello there".to_owned();
    assert_eq!(
        validate_words(&[segment(vec![word(" a", 0.0, 0.3)]), no_words], 5.0),
        Err(WordError::MissingWords { segment: 1 })
    );

    let mut blank = segment(Vec::new());
    blank.text = "  ".to_owned();
    assert_eq!(validate_words(&[blank], 5.0), Ok(()));
}

#[test]
fn calibration_shifts_once_and_clamps_at_zero() {
    let raw = vec![segment(vec![
        word(" early", 0.01, 0.03),
        word(" mid", 1.0, 1.5),
    ])];

    let mut shifted = raw.clone();
    apply_offset(&mut shifted, -40);
    let w = &shifted[0].words;
    assert_eq!((w[0].start_s, w[0].end_s), (0.0, 0.001));
    assert!((w[1].start_s - 0.96).abs() < 1e-9 && (w[1].end_s - 1.46).abs() < 1e-9);
    assert_eq!(shifted[0].start_s, 0.0);
    assert!((shifted[0].end_s - 1.46).abs() < 1e-9);

    let mut later = raw.clone();
    apply_offset(&mut later, 80);
    assert!((later[0].words[1].start_s - 1.08).abs() < 1e-9);

    // finish_segments is the one place it happens: exactly one shift, then validation.
    let checked = finish_segments(raw.clone(), 80, 10.0).map(|c| c.into_vec());
    assert_eq!(checked, Ok(later));
    assert!(matches!(
        finish_segments(raw, 10_000, 10.0),
        Err(WordError::OutOfRange { .. })
    ));
}

#[test]
fn options_refuse_word_timestamps_off_and_out_of_range_values() {
    assert!(AsrOptions::default().validate().is_ok());
    let off = AsrOptions {
        word_timestamps: false,
        ..AsrOptions::default()
    };
    assert!(
        matches!(off.validate(), Err(AsrError::Unsupported(m)) if m.contains("word_timestamps"))
    );
    let mut bad = AsrOptions::default();
    bad.vad.threshold = 1.5;
    assert!(matches!(bad.validate(), Err(AsrError::Unsupported(_))));
    let greedy_zero = AsrOptions {
        beam: 0,
        ..AsrOptions::default()
    };
    assert!(greedy_zero.validate().is_err());
}
