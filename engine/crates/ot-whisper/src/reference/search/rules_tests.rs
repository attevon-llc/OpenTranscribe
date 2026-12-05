//! Unit tests of the logit rules on a 12-id vocabulary: text 0..4, eot 4, sot 5, nospeech 6,
//! notimestamps 7, timestamps 8..=11.

use super::*;

fn special() -> SpecialTokens {
    SpecialTokens::new(4, 5, 6, 7, 12).unwrap()
}

fn rules() -> LogitRules {
    LogitRules {
        special: special(),
        suppress: Vec::new(),
        suppress_begin: Vec::new(),
        repetition_penalty: 1.0,
        no_repeat_ngram_size: 0,
        timestamps: None,
        arithmetic: Arithmetic::F32,
    }
}

/// The ids left enabled after the rules.
fn allowed(rules: &LogitRules, generated: &[u32], logits: &[f32]) -> Vec<u32> {
    let mut logits = logits.to_vec();
    rules.apply(generated, &mut logits);
    (0u32..)
        .zip(&logits)
        .filter(|(_, l)| **l > rules.arithmetic.disabled())
        .map(|(t, _)| t)
        .collect()
}

const FLAT: [f32; 12] = [0.0; 12];

#[test]
fn repetition_penalty_scales_each_distinct_token_once() {
    let rules = LogitRules {
        repetition_penalty: 2.0,
        ..rules()
    };
    let mut logits = [-1.0, 4.0, 3.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0];
    rules.apply(&[0, 1, 1, 1], &mut logits);
    assert_eq!(&logits[..3], &[-2.0, 2.0, 3.0]);
}

#[test]
fn under_fp16_the_penalty_itself_is_rounded_to_half() {
    // 1.3 is 1.2998046875 in half; 1.0 / that, rounded to half, is 0.76953125.
    let rules = LogitRules {
        repetition_penalty: 1.3,
        arithmetic: Arithmetic::F16,
        ..rules()
    };
    let mut logits = FLAT;
    logits[1] = 1.0;
    rules.apply(&[1], &mut logits);
    assert_eq!(logits[1], 0.769_531_25);
}

#[test]
fn no_repeat_ngram_bans_what_followed_the_last_n_minus_one_tokens() {
    let with = |n| LogitRules {
        no_repeat_ngram_size: n,
        ..rules()
    };
    // [1, 2, 3, 1]: after the 1-gram [1], 2 followed once.
    assert_eq!(
        allowed(&with(2), &[1, 2, 3, 1], &FLAT),
        [0, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    );
    // [1, 2, 3, 1, 2]: after [1, 2], 3 followed.
    assert!(!allowed(&with(3), &[1, 2, 3, 1, 2], &FLAT).contains(&3));
    // n = 1 bans every generated token.
    assert_eq!(allowed(&with(1), &[2, 0], &FLAT)[..2], [1, 3]);
    // Shorter than n: nothing.
    assert_eq!(allowed(&with(3), &[1, 1], &FLAT).len(), 12);
}

#[test]
fn begin_suppression_applies_at_the_first_step_only() {
    let rules = LogitRules {
        suppress: vec![6],
        suppress_begin: vec![0, 4],
        ..rules()
    };
    assert_eq!(allowed(&rules, &[], &FLAT), [1, 2, 3, 5, 7, 8, 9, 10, 11]);
    assert_eq!(
        allowed(&rules, &[1], &FLAT),
        [0, 1, 2, 3, 4, 5, 7, 8, 9, 10, 11]
    );
}

fn timestamped(max_initial: u32) -> LogitRules {
    LogitRules {
        timestamps: Some(max_initial),
        ..rules()
    }
}

#[test]
fn the_first_token_is_a_timestamp_up_to_the_max_initial_index() {
    assert_eq!(allowed(&timestamped(1), &[], &FLAT), [8, 9]);
    assert_eq!(allowed(&timestamped(50), &[], &FLAT), [8, 9, 10, 11]);
}

#[test]
fn a_timestamp_pair_must_be_followed_by_text() {
    assert_eq!(
        allowed(&timestamped(50), &[8, 2, 9, 9], &FLAT),
        [0, 1, 2, 3, 4, 5, 6]
    );
    // A single first token is its own penultimate: text must follow.
    assert_eq!(
        allowed(&timestamped(50), &[9], &FLAT),
        [0, 1, 2, 3, 4, 5, 6]
    );
}

#[test]
fn a_single_timestamp_closes_with_eot_or_a_timestamp_not_below_it() {
    // [8, 2, 10]: text below eot is banned and timestamps below 10; the specials between eot
    // and the first timestamp stay, as upstream (only `0..eot` is banned). eot is made likely
    // so that the timestamp-mass rule leaves the non-timestamp side alone.
    let mut logits = FLAT;
    logits[4] = 5.0;
    assert_eq!(
        allowed(&timestamped(50), &[8, 2, 10], &logits),
        [4, 5, 6, 10, 11]
    );
    // With flat logits the two timestamps' mass wins and even eot is banned.
    assert_eq!(allowed(&timestamped(50), &[8, 2, 10], &FLAT), [10, 11]);
}

#[test]
fn after_text_timestamps_must_increase() {
    let mut logits = FLAT;
    logits[0] = 9.0; // text dominates, so the mass rule does not fire
    assert_eq!(
        allowed(&timestamped(50), &[8, 2, 9, 3], &logits),
        [0, 1, 2, 3, 4, 5, 6, 10, 11]
    );
}

#[test]
fn timestamp_mass_above_the_best_text_token_bans_text() {
    // Four timestamps at 0 against text at 0: log(4) of mass beats any single text token.
    assert_eq!(allowed(&timestamped(50), &[8, 2], &FLAT), [9, 10, 11]);
    let mut logits = FLAT;
    logits[2] = 3.0; // one text token above the timestamps' log-sum-exp (log 3 ≈ 1.1)
    assert!(allowed(&timestamped(50), &[8, 2], &logits).contains(&2));
}

#[test]
fn bans_use_the_arithmetic_disable_value() {
    let mut logits = FLAT;
    LogitRules {
        suppress: vec![3],
        ..rules()
    }
    .apply(&[], &mut logits);
    assert_eq!(logits[3], f32::MIN);
    let mut logits = FLAT;
    LogitRules {
        suppress: vec![3],
        arithmetic: Arithmetic::F16,
        ..rules()
    }
    .apply(&[], &mut logits);
    assert_eq!(logits[3], f32::NEG_INFINITY);
}

#[test]
fn log_softmax_normalises_and_no_speech_reads_the_raw_softmax() {
    let rules = rules();
    let mut logits = FLAT;
    logits[6] = 2.0_f32.ln() + 11.0_f32.ln(); // weight 22 of 33
    let total: f32 = rules.log_softmax(&logits).iter().map(|l| l.exp()).sum();
    assert!((total - 1.0).abs() < 1e-6);
    assert!((rules.no_speech_prob(&logits) - 2.0 / 3.0).abs() < 1e-6);
}
