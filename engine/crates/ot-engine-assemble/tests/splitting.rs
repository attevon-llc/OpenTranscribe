//! Properties of sentence splitting on any mix of sentences and respelled words. Needs the NLTK
//! `punkt_tab` English model, so they are `#[ignore]`d like the other punkt-backed tests.
//! Docs: https://docs.rs/proptest/1.12.0/proptest/

#![expect(
    clippy::expect_used,
    clippy::panic,
    reason = "tests assert by panicking"
)]
#![expect(
    dead_code,
    reason = "each test file uses a different part of the harness"
)]

mod common;

use common::punkt;
use ot_engine_assemble::{Segment, Word, split_sentences};
use proptest::prelude::*;

fn flat_words(segments: &[Segment]) -> Vec<(String, u64, u64)> {
    segments
        .iter()
        .flat_map(|s| &s.words)
        .map(|w| (w.text.clone(), w.start.to_bits(), w.end.to_bits()))
        .collect()
}

const SENTENCES: [&str; 6] = [
    "Dr. Smith went home.",
    "He slept soundly.",
    "Then he woke up at 5 p.m. today.",
    "Really?",
    "Yes!",
    "It costs 3.5 dollars.",
];

/// A segment of several sentences whose words are in order on a 10 ms grid, some of them
/// respelled so that no sentence contains them, and with a speaker.
fn spoken_segment() -> impl Strategy<Value = Segment> {
    (
        prop::collection::vec(prop::sample::select(SENTENCES.to_vec()), 2..5),
        prop::collection::vec(any::<bool>(), 40),
        prop::option::of(Just("SPEAKER_01".to_owned())),
    )
        .prop_map(|(sentences, respell, speaker)| {
            let text = sentences.join(" ");
            let mut tick = 0_u32;
            let words = text
                .split_whitespace()
                .enumerate()
                .map(|(i, w)| {
                    let spelled = if respell[i % respell.len()] && i % 3 == 0 {
                        "qqq"
                    } else {
                        w
                    };
                    let word = Word::new(
                        format!(" {spelled}"),
                        f64::from(tick) / 100.0,
                        f64::from(tick + 30) / 100.0,
                        0.9,
                    );
                    tick += 40;
                    word
                })
                .collect();
            let mut segment = Segment::new(text, 0.0, f64::from(tick) / 100.0, words);
            segment.speaker = speaker;
            segment
        })
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(200))]

    /// Splitting into sentences loses no word, keeps them in order with their times, never ends a
    /// piece before it starts, and gives every piece the segment's speaker.
    #[test]
    #[ignore = "needs the NLTK punkt_tab English model: OT_PUNKT_PARAMS_DIR, NLTK_DATA or ~/nltk_data"]
    fn splitting_keeps_every_word_in_order(input in spoken_segment()) {
        let tokenizer = punkt();
        let before = flat_words(std::slice::from_ref(&input));
        let speaker = input.speaker.clone();
        let out = split_sentences(vec![input], &tokenizer);
        prop_assert_eq!(flat_words(&out), before);
        for piece in &out {
            prop_assert!(piece.start <= piece.end, "{piece:?}");
            prop_assert_eq!(&piece.speaker, &speaker);
        }
    }
}
