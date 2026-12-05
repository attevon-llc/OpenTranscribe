//! Properties that hold for any transcript, whatever the Python goldens happen to contain.
//! Docs: https://docs.rs/proptest/1.12.0/proptest/

use ot_engine_assemble::{
    Granularity, Segment, SmoothingConfig, Turn, Word, assign_speakers, clean_segments,
    deduplicate_segments, finalize_segments,
};
use proptest::prelude::*;

const TEXTS: [&str; 6] = [
    "yeah.",
    "right.",
    "so I think that is right",
    "the end",
    "ok then",
    "a b c",
];

fn word_strategy() -> impl Strategy<Value = (String, u32, u32)> {
    ("[a-z]{1,5}", 0u32..2000, 1u32..120)
}

/// A segment on a 10 ms grid whose words lie inside it.
fn segment_strategy() -> impl Strategy<Value = Segment> {
    (
        prop::sample::select(TEXTS.to_vec()),
        0u32..6000,
        1u32..2500,
        prop::collection::vec(word_strategy(), 0..6),
    )
        .prop_map(|(text, start, len, words)| {
            let at = |ticks: u32| f64::from(ticks) / 100.0;
            let words = words
                .into_iter()
                .map(|(w, offset, dur)| {
                    let s = start + offset % len;
                    Word::new(format!(" {w}"), at(s), at(s + dur), 0.9)
                })
                .collect();
            Segment::new(text, at(start), at(start + len), words)
        })
}

fn segments() -> impl Strategy<Value = Vec<Segment>> {
    prop::collection::vec(segment_strategy(), 0..10)
}

fn turns() -> impl Strategy<Value = Vec<Turn>> {
    prop::collection::vec(
        (
            0u32..8000,
            1u32..2000,
            prop::sample::select(vec!["SPEAKER_00", "SPEAKER_01", "SPEAKER_2"]),
        ),
        1..8,
    )
    .prop_map(|raw| {
        raw.into_iter()
            .map(|(start, len, speaker)| Turn {
                start: f64::from(start) / 100.0,
                end: f64::from(start + len) / 100.0,
                speaker: speaker.to_owned(),
            })
            .collect()
    })
}

fn flat_words(segments: &[Segment]) -> Vec<(String, u64, u64)> {
    segments
        .iter()
        .flat_map(|s| &s.words)
        .map(|w| (w.text.clone(), w.start.to_bits(), w.end.to_bits()))
        .collect()
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(200))]

    /// Every word is kept once with its text and times, and gets exactly one speaker, one of the
    /// turns' labels; so does every segment.
    #[test]
    fn assignment_labels_every_word_once_and_changes_nothing_else(
        mut input in segments(), turns in turns(), by_segment in any::<bool>(),
    ) {
        let before = flat_words(&input);
        let granularity = if by_segment { Granularity::Segment } else { Granularity::Word };
        assign_speakers(&mut input, &turns, granularity);
        prop_assert_eq!(flat_words(&input), before);
        let labels: Vec<&str> = turns.iter().map(|t| t.speaker.as_str()).collect();
        for segment in &input {
            prop_assert!(segment.speaker.as_deref().is_some_and(|s| labels.contains(&s)));
            for word in &segment.words {
                prop_assert!(word.speaker.as_deref().is_some_and(|s| labels.contains(&s)));
            }
        }
    }

    /// Smoothing, resegmenting and merging never lose, add, reorder or retime a word, and leave
    /// every word with a speaker.
    #[test]
    fn finalizing_keeps_the_word_sequence(
        mut input in segments(), turns in turns(), margin in 0.0f64..1.0,
    ) {
        assign_speakers(&mut input, &turns, Granularity::Word);
        let before = flat_words(&input);
        let cfg = SmoothingConfig { margin_threshold: margin, ..SmoothingConfig::default() };
        let out = finalize_segments(input, Some(&cfg));
        prop_assert_eq!(flat_words(&out), before);
        prop_assert!(out.iter().flat_map(|s| &s.words).all(|w| w.speaker.is_some()));
    }

    /// After cleaning, no segment and no word ends before it starts, and each segment either
    /// starts no earlier than the furthest end before it or lies wholly inside what came before.
    #[test]
    fn cleaned_segments_never_invert_and_tile_except_when_nested(input in segments()) {
        let out = clean_segments(input, None);
        let mut furthest = f64::NEG_INFINITY;
        for segment in &out {
            prop_assert!(segment.start <= segment.end, "{segment:?}");
            prop_assert!(segment.words.iter().all(|w| w.start <= w.end), "{segment:?}");
            prop_assert!(
                segment.start >= furthest || segment.end <= furthest,
                "{segment:?} against {furthest}"
            );
            furthest = furthest.max(segment.end);
        }
    }

    /// Dedup returns segments sorted by start and keeps no more than it was given.
    #[test]
    fn dedup_sorts_and_only_removes(input in segments()) {
        let n = input.len();
        let out = deduplicate_segments(input);
        prop_assert!(out.len() <= n);
        prop_assert!(out.windows(2).all(|p| p[0].start <= p[1].start));
    }

    /// Running dedup on its own output removes nothing more.
    #[test]
    fn dedup_is_idempotent(input in segments()) {
        let once = deduplicate_segments(input);
        let twice = deduplicate_segments(once.clone());
        prop_assert_eq!(once, twice);
    }
}
