//! `goldens_equal_python`: every stage of the Rust port equals what the Python oracle wrote.
//! The goldens and how they are made: `scripts/engine_fixtures/gen_assembly_goldens.py`.

#![expect(
    clippy::expect_used,
    clippy::panic,
    reason = "tests assert by panicking"
)]

mod common;

use common::{Case, assert_stage, case_names, load, punkt};
use ot_engine_assemble::{
    AssembleConfig, SmoothingConfig, assemble, assign_speakers, clamp_overlapping_timestamps,
    clean_segments, deduplicate_segments, finalize_segments, split_sentences,
};

fn dedup_and_clamp(segments: Vec<ot_engine_assemble::Segment>) -> Vec<ot_engine_assemble::Segment> {
    let mut out = deduplicate_segments(segments);
    clamp_overlapping_timestamps(&mut out);
    out
}

/// Dedup and clamp on the raw segments, for the cases that record that stage.
#[test]
fn dedup_and_clamp_equal_python_on_raw_segments() {
    let mut checked = 0;
    for name in case_names() {
        let case: Case = load(&name);
        if case.stage("dedup_clamp").is_some() {
            assert_stage(
                &case,
                "dedup_clamp",
                &dedup_and_clamp(case.raw.clone()),
                false,
            );
            checked += 1;
        }
    }
    assert!(
        checked >= 15,
        "only {checked} cases carry the dedup_clamp stage"
    );
}

/// Dedup and clamp on Python's own sentence-split output, so they are tested on the real
/// Karpathy segments without needing the splitter.
#[test]
fn dedup_and_clamp_equal_python_after_the_python_split() {
    for name in case_names() {
        let case = load(&name);
        let split = case
            .stage("split")
            .expect("every case records the split stage");
        assert_stage(&case, "clean", &dedup_and_clamp(split), false);
    }
}

/// Speaker assignment on Python's own cleaned segments: labels, margins (to the last bit of the
/// f32 sum) and the segment labels. Cases without turns are `assemble`'s `SPEAKER_00` path.
#[test]
fn assign_speakers_equals_python() {
    let mut checked = 0;
    for name in case_names() {
        let case = load(&name);
        if case.turns.is_empty() {
            continue;
        }
        let mut segments = case
            .stage("clean")
            .expect("every case records the clean stage");
        assign_speakers(&mut segments, &case.turns, case.granularity);
        assert_stage(&case, "assigned", &segments, true);
        checked += 1;
    }
    assert!(checked >= 15, "only {checked} cases have turns");
}

/// Boundary smoothing, resegmentation and merging on Python's own assigned segments, with
/// smoothing off and on; the transient margins must survive both.
#[test]
fn finalize_segments_equals_python_with_smoothing_off_and_on() {
    let off = SmoothingConfig {
        enabled: false,
        ..SmoothingConfig::default()
    };
    for name in case_names() {
        let case = load(&name);
        let assigned = case
            .stage("assigned")
            .expect("every case records the assigned stage");
        assert_stage(
            &case,
            "finalized_off",
            &finalize_segments(assigned.clone(), Some(&off)),
            true,
        );
        assert_stage(
            &case,
            "finalized_on",
            &finalize_segments(assigned, Some(&case.smoothing_on)),
            true,
        );
    }
}

const NEEDS_MODEL: &str =
    "needs the NLTK punkt_tab English model: OT_PUNKT_PARAMS_DIR, NLTK_DATA or ~/nltk_data";

/// `sentence_split_points_equal_nltk`: the Punkt port finds NLTK's sentence spans, to the code
/// point, in every raw segment of every case.
#[test]
#[ignore = "needs the NLTK punkt_tab English model: OT_PUNKT_PARAMS_DIR, NLTK_DATA or ~/nltk_data"]
fn sentence_split_points_equal_nltk() {
    let tokenizer = punkt();
    let (mut texts, mut spans) = (0, 0);
    for name in case_names() {
        let case = load(&name);
        assert_eq!(case.raw.len(), case.sentence_spans.len(), "{name}");
        for (i, (segment, want)) in case.raw.iter().zip(&case.sentence_spans).enumerate() {
            let text = segment
                .text
                .trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c));
            let Some(want) = want else {
                assert!(text.is_empty(), "{name} segment {i}");
                continue;
            };
            assert_eq!(
                &tokenizer.span_tokenize(text),
                want,
                "{name} segment {i}: {text:?}"
            );
            texts += 1;
            spans += want.len();
        }
    }
    assert!(
        texts >= 100 && spans >= 150,
        "{texts} texts, {spans} spans: {NEEDS_MODEL}"
    );
}

/// Sentence splitting alone, then the whole `clean_segments`, against Python's `split` and
/// `clean` stages.
#[test]
#[ignore = "needs the NLTK punkt_tab English model: OT_PUNKT_PARAMS_DIR, NLTK_DATA or ~/nltk_data"]
fn split_and_clean_equal_python() {
    let tokenizer = punkt();
    for name in case_names() {
        let case = load(&name);
        assert_stage(
            &case,
            "split",
            &split_sentences(case.raw.clone(), &tokenizer),
            false,
        );
        assert_stage(
            &case,
            "clean",
            &clean_segments(case.raw.clone(), Some(&tokenizer)),
            false,
        );
    }
}

/// The whole chain, raw recognition and turns in, finished transcript out, with boundary
/// smoothing off and on.
#[test]
#[ignore = "needs the NLTK punkt_tab English model: OT_PUNKT_PARAMS_DIR, NLTK_DATA or ~/nltk_data"]
fn assemble_equals_python_end_to_end() {
    let tokenizer = punkt();
    for name in case_names() {
        let case = load(&name);
        for (stage, smoothing) in [
            ("finalized_off", None),
            ("finalized_on", Some(case.smoothing_on.clone())),
        ] {
            let config = AssembleConfig {
                dedup: true,
                granularity: case.granularity,
                smoothing,
            };
            let got = assemble(&case.raw, &case.turns, &config, Some(&tokenizer))
                .expect("the goldens hold finite times");
            assert_stage(&case, stage, &got.segments, true);
        }
    }
}
