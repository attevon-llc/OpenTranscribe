//! Committed words are append-only (plan section 8.4): whatever the decoder says next, a word
//! once committed never changes, and a word is committed only when two consecutive hypotheses
//! agree on it.

use ot_engine_live::asr::agreement::{AgreementConfig, LocalAgreement};
use ot_engine_live::asr::decoder::{Decoded, TimedWord};
use ot_engine_live::protocol::SAMPLE_RATE;
use proptest::prelude::*;

fn hypothesis(texts: &[u8], jitter: &[u8]) -> Decoded {
    let words = texts
        .iter()
        .zip(jitter)
        .enumerate()
        .map(|(i, (t, j))| {
            let start = f64::from(u32::try_from(i).unwrap_or(0)) * 0.3 + f64::from(*j) * 0.001;
            TimedWord {
                start,
                end: start + 0.25,
                text: ["a", "b", "c", "d"][usize::from(*t % 4)].to_owned(),
                conf: 1.0,
            }
        })
        .collect();
    Decoded {
        words,
        segment_ends: Vec::new(),
        alignatt: None,
    }
}

fn updates() -> impl Strategy<Value = Vec<(Vec<u8>, Vec<u8>)>> {
    prop::collection::vec(
        (
            prop::collection::vec(0_u8..4, 0..9),
            prop::collection::vec(0_u8..40, 9),
        ),
        1..14,
    )
}

proptest! {
    #![proptest_config(ProptestConfig { failure_persistence: None, ..ProptestConfig::default() })]

    #[test]
    fn committed_is_append_only_and_only_what_two_hypotheses_agree_on(seq in updates()) {
        let mut la = LocalAgreement::new(AgreementConfig::default(), " ");
        la.begin(0.0, 0);
        let mut samples = 0_u64;
        for (texts, jitter) in &seq {
            samples += u64::from(SAMPLE_RATE);
            let before: Vec<TimedWord> = la.committed().to_vec();
            let previous_tail: Vec<String> =
                la.tentative().iter().map(|w| w.text.clone()).collect();
            let update = la.update(&hypothesis(texts, jitter), samples);
            prop_assert_eq!(&la.committed()[..before.len()], &before[..]);
            prop_assert_eq!(la.committed().len(), before.len() + update.committed.len());
            let agreed: Vec<&str> = update.committed.iter().map(|w| w.text.as_str()).collect();
            let expected: Vec<&str> =
                previous_tail.iter().take(agreed.len()).map(String::as_str).collect();
            prop_assert_eq!(agreed, expected);
        }
    }
}
