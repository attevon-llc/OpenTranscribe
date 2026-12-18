//! `Rules` equal sherpa-onnx's `Endpoint::IsEndpoint` on every row of
//! `tests/fixtures/live/endpoint_rules.json` (scripts/bench/live_goldens/gen_endpoint_rules.py).
//!
//! Tolerance: **exact**. The output is which rules activate; the inputs are `f32` products and
//! comparisons done as the C++ does, so a boundary row (240 frames against 2.4 s) is decided by the
//! same `float` rounding in both. The library is not given a looser comparison than the reference.
//!
//! The frame arithmetic of `IsEndpoint` (`frames * frame_shift`, both `float`, and "contains
//! non-silence" as `utterance_length > trailing_silence`) is done here, in `f32`, as the C++ does;
//! the library takes seconds.

use std::collections::BTreeMap;

use ot_engine_vad::endpoint::{Rule, RuleInput, Rules};
use serde::Deserialize;

const GOLDEN: &str = include_str!("fixtures/live/endpoint_rules.json");

#[derive(Deserialize)]
struct Golden {
    frame_shift_s: f32,
    configs: BTreeMap<String, Config>,
}

#[derive(Deserialize)]
struct Config {
    rules: [Spec; 3],
    rows: Vec<(u32, u32, Vec<u8>, u8)>,
}

#[derive(Deserialize)]
struct Spec {
    must_contain_nonsilence: bool,
    min_trailing_silence: f32,
    min_utterance_length: f32,
}

fn rule_number(rule: Option<Rule>) -> u8 {
    rule.map_or(0, Rule::number)
}

#[test]
fn every_row_matches_the_reference() -> Result<(), serde_json::Error> {
    let golden: Golden = serde_json::from_str(GOLDEN)?;
    assert_eq!(golden.configs.len(), 3);
    for (name, config) in &golden.configs {
        let [r1, r2, r3] = &config.rules;
        assert!(
            !r1.must_contain_nonsilence
                && r2.must_contain_nonsilence
                && !r3.must_contain_nonsilence
        );
        assert_eq!(
            (r1.min_utterance_length, r2.min_utterance_length),
            (0.0, 0.0)
        );
        assert_eq!(r3.min_trailing_silence, 0.0);
        let rules = Rules::new(
            r1.min_trailing_silence,
            r2.min_trailing_silence,
            r3.min_utterance_length,
        );
        assert!(config.rows.len() > 100, "{name} lost rows");
        for (utterance_frames, trailing_frames, fired, first) in &config.rows {
            let utterance_s = *utterance_frames as f32 * golden.frame_shift_s;
            let trailing_s = *trailing_frames as f32 * golden.frame_shift_s;
            let input = RuleInput {
                contains_nonsilence: utterance_s > trailing_s,
                trailing_silence_s: trailing_s,
                utterance_s,
            };
            let got: Vec<u8> = (1..=3u8)
                .zip(rules.activated(&input))
                .filter(|(_, on)| *on)
                .map(|(n, _)| n)
                .collect();
            let at = format!("{name}: {utterance_frames} frames, {trailing_frames} trailing");
            assert_eq!(&got, fired, "{at}");
            assert_eq!(rule_number(rules.first(&input)), *first, "{at}");
        }
    }
    Ok(())
}

#[test]
fn rule_two_needs_something_decoded() {
    let rules = Rules::new(2.4, 1.2, 20.0);
    let silent = RuleInput {
        contains_nonsilence: false,
        trailing_silence_s: 1.5,
        utterance_s: 3.0,
    };
    assert_eq!(rules.first(&silent), None);
    let decoded = RuleInput {
        contains_nonsilence: true,
        ..silent
    };
    assert_eq!(rules.first(&decoded), Some(Rule::SilenceAfterSpeech));
}

#[test]
fn rule_one_fires_on_silence_alone_and_wins_over_the_others() {
    let rules = Rules::new(2.4, 1.2, 20.0);
    let all = RuleInput {
        contains_nonsilence: true,
        trailing_silence_s: 2.5,
        utterance_s: 21.0,
    };
    assert_eq!(rules.activated(&all), [true, true, true]);
    assert_eq!(rules.first(&all), Some(Rule::SilenceTimeout));
}
