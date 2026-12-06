//! Offsets are code points, as Python's: a planted entity behind any mix of multi-byte text is
//! found at the code-point span that holds it, and no span ends past the text.

use std::sync::OnceLock;

use ot_pii::{Analyzer, Error, NlpArtifacts};
use proptest::prelude::*;

const ENTITIES: [(&str, &str); 5] = [
    ("CREDIT_CARD", "4111 1111 1111 1111"),
    ("EMAIL_ADDRESS", "jane.doe@example.com"),
    ("US_SSN", "078-05-1123"),
    ("IBAN_CODE", "DE89 3704 0044 0532 0130 00"),
    ("IP_ADDRESS", "192.0.2.17"),
];
const PIECES: [&str; 8] = [
    "é ",
    "中文 ",
    "😀 ",
    "a ",
    "  ",
    "добрый ",
    "ß ",
    "\u{301} ",
];

fn analyzer() -> Result<&'static Analyzer, &'static Error> {
    static ANALYZER: OnceLock<Result<Analyzer, Error>> = OnceLock::new();
    ANALYZER.get_or_init(Analyzer::new).as_ref()
}

fn padding() -> impl Strategy<Value = String> {
    prop::collection::vec(prop::sample::select(PIECES.to_vec()), 0..12).prop_map(|v| v.concat())
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(64))]

    #[test]
    fn planted_entities_are_found_at_their_code_points(
        before in padding(),
        after in padding(),
        which in 0..ENTITIES.len(),
    ) {
        let analyzer = analyzer().map_err(|e| TestCaseError::fail(e.to_string()))?;
        let (entity, value) = ENTITIES[which];
        let text = format!("{before}{value} {after}");
        let start = before.chars().count();
        let end = start + value.chars().count();
        let results = analyzer
            .analyze(&text, &NlpArtifacts::default())
            .map_err(|e| TestCaseError::fail(e.to_string()))?;
        let len = text.chars().count();
        for r in &results {
            prop_assert!(r.end <= len, "{r:?} ends past {len}");
        }
        prop_assert!(
            results.iter().any(|r| r.entity_type == entity && r.start == start && r.end == end),
            "{entity} not at {start}..{end} in {text:?}: {results:?}"
        );
    }
}
