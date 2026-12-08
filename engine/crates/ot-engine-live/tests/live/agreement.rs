//! LocalAgreement-2 against the reference's own output (plan section 3, P1): every update of
//! every case in `fixtures/la2/la2.json` must reproduce what `whisper_online.py` did.

use ot_engine_live::asr::agreement::{AgreementConfig, LocalAgreement};
use ot_engine_live::asr::decoder::{Decoded, TimedWord};
use serde_json::Value;

const TOL: f64 = 1e-6;

fn num(v: &Value) -> f64 {
    v.as_f64().expect("a number")
}

fn word(v: &Value) -> TimedWord {
    TimedWord {
        start: num(&v[0]),
        end: num(&v[1]),
        text: v[2].as_str().expect("text").to_owned(),
        conf: 1.0,
    }
}

fn words(v: &Value) -> Vec<TimedWord> {
    v.as_array().expect("words").iter().map(word).collect()
}

fn assert_words(got: &[TimedWord], want: &Value, what: &str) {
    let want = words(want);
    assert_eq!(
        got.iter().map(|w| w.text.as_str()).collect::<Vec<_>>(),
        want.iter().map(|w| w.text.as_str()).collect::<Vec<_>>(),
        "{what}: words"
    );
    for (g, w) in got.iter().zip(&want) {
        assert!((g.start - w.start).abs() < TOL, "{what}: start {g:?} {w:?}");
        assert!((g.end - w.end).abs() < TOL, "{what}: end {g:?} {w:?}");
    }
}

fn near(got: f64, want: &Value, what: &str) {
    assert!((got - num(want)).abs() < TOL, "{what}: {got} vs {want}");
}

fn static_sep(sep: &str) -> &'static str {
    if sep.is_empty() { "" } else { " " }
}

fn run_case(case: &Value) {
    let name = case["name"].as_str().expect("name");
    let sep = static_sep(case["sep"].as_str().expect("sep"));
    let cfg = AgreementConfig {
        trim_buffer_s: num(&case["trimming"][1]),
        ..AgreementConfig::default()
    };
    assert_eq!(case["trimming"][0], "segment", "{name}");
    let mut la = LocalAgreement::new(cfg, sep);
    la.begin(0.0, 0);
    let mut end_sample = 0_u64;
    let mut all = Vec::new();
    for (i, step) in case["steps"].as_array().expect("steps").iter().enumerate() {
        let at = format!("{name} step {i}");
        end_sample += step["audio_added_samples"].as_u64().expect("samples");
        near(
            la.offset_s(),
            &step["offset_before"],
            &format!("{at} offset_before"),
        );
        assert_eq!(
            la.prompt(),
            step["prompt"].as_str().expect("prompt"),
            "{at}: prompt"
        );
        let decoded = Decoded {
            words: words(&step["hypothesis"]),
            segment_ends: step["segment_ends"]
                .as_array()
                .expect("ends")
                .iter()
                .map(num)
                .collect(),
            alignatt: None,
        };
        let update = la.update(&decoded, end_sample);
        assert_words(
            &update.committed,
            &step["committed"],
            &format!("{at} committed"),
        );
        all.extend(update.committed);
        assert_words(
            la.tentative(),
            &step["tentative"],
            &format!("{at} tentative"),
        );
        near(
            la.offset_s(),
            &step["buffer_time_offset"],
            &format!("{at} buffer_time_offset"),
        );
        assert_eq!(
            end_sample - la.start_sample(),
            step["audio_samples"].as_u64().expect("audio_samples"),
            "{at}: audio left"
        );
        near(
            la.last_committed_time(),
            &step["last_commited_time"],
            &format!("{at} last_commited_time"),
        );
    }
    let tail = la.finish(end_sample);
    let fin = &case["finish"];
    assert_eq!(
        tail.iter()
            .map(|w| w.text.as_str())
            .collect::<Vec<_>>()
            .join(sep),
        fin["text"].as_str().expect("text"),
        "{name}: finish text"
    );
    if let (Some(first), Some(last)) = (tail.first(), tail.last()) {
        near(first.start, &fin["start"], &format!("{name} finish start"));
        near(last.end, &fin["end"], &format!("{name} finish end"));
    }
    near(
        la.offset_s(),
        &fin["buffer_time_offset"],
        &format!("{name} finish offset"),
    );
    assert_words(
        la.committed(),
        &case["all_committed"],
        &format!("{name} all committed"),
    );
    assert_eq!(all.len(), la.committed().len(), "{name}: deltas add up");
}

#[test]
fn every_golden_update_matches_whisper_streaming() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/la2/la2.json");
    let doc: Value =
        serde_json::from_str(&std::fs::read_to_string(path).expect("golden")).expect("json");
    let cases = doc["cases"].as_array().expect("cases");
    assert!(
        cases.len() >= 26,
        "the golden holds the written and the seeded cases"
    );
    for case in cases {
        run_case(case);
    }
}
