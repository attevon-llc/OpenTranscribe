//! `ctc::forced_align` and `ctc::token_spans` against torchaudio 2.11.0's `forced_align` and
//! `merge_tokens` on the seeded cases of `scripts/bench/align_oracle/ctc_refs.py`
//! (`tests/fixtures/forced_align.json`): the same path, frame for frame.

use ot_engine_align::ctc::{Emissions, forced_align, labels, token_spans};
use serde::Deserialize;

type TestResult = Result<(), Box<dyn std::error::Error>>;

#[derive(Debug, Deserialize)]
struct Case {
    width: usize,
    frames: usize,
    blank: u32,
    targets: Vec<u32>,
    log_probs: Vec<f32>,
    labels: Vec<u32>,
    spans: Vec<(u32, usize, usize)>,
}

#[derive(Debug, Deserialize)]
struct Fixture {
    torchaudio: String,
    cases: Vec<Case>,
}

#[test]
fn every_case_takes_torchaudios_path() -> TestResult {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/forced_align.json"
    );
    let fixture: Fixture = serde_json::from_str(&std::fs::read_to_string(path)?)?;
    assert_eq!(fixture.torchaudio, "2.11.0");
    assert!(fixture.cases.len() >= 64);
    let mut tight = 0;
    for (k, case) in fixture.cases.iter().enumerate() {
        let e = Emissions::new(case.log_probs.clone(), case.frames, case.width)?;
        let path = forced_align(&e, &case.targets, case.blank)?;
        assert_eq!(
            labels(&path, &case.targets, case.blank),
            case.labels,
            "case {k}: labels differ"
        );
        let spans: Vec<(u32, usize, usize)> = token_spans(&path)
            .iter()
            .map(|s| (case.targets[s.target], s.start, s.end))
            .collect();
        assert_eq!(spans, case.spans, "case {k}: spans differ");
        assert_eq!(spans.len(), case.targets.len(), "case {k}: a target lost");
        let repeats = case.targets.windows(2).filter(|w| w[0] == w[1]).count();
        tight += usize::from(case.frames == case.targets.len() + repeats);
    }
    assert!(tight >= 8, "only {tight} tight cases");
    Ok(())
}
