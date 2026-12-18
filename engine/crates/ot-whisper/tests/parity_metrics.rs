//! The comparison helpers every Whisper kernel and stage test is judged with (WN plan 3.2).
//!
//! A planted one-ulp difference must fail the exact class and pass the one-rounding class; the
//! token metrics are checked on pairs whose answer is known by hand; reports are byte-identical
//! whatever order metrics were added in.

use half::f16;
use ot_whisper::parity::{
    Agreement, Hypothesis, HypothesisWord, ParityError, Scale, ScoreReport, ToleranceFile,
    compare_f16, compare_f32, compare_tokens, token_edit_distance, ulp_distance_f16,
};

const TOLERANCES: &str = include_str!("kernel_tolerances.toml");

fn file_with(kernel: &str, class: &str) -> Result<ToleranceFile, ParityError> {
    ToleranceFile::parse(&format!(
        "{TOLERANCES}\n[kernels.{kernel}]\nclass = \"{class}\"\n"
    ))
}

fn halves(values: &[f32]) -> Vec<f16> {
    values.iter().map(|v| f16::from_f32(*v)).collect()
}

#[test]
fn a_planted_one_ulp_difference_fails_exact_and_passes_one_rounding() -> Result<(), ParityError> {
    let expected: Vec<f16> = (0..10_000)
        .map(|i| f16::from_f32(1.0 + i as f32 * 1e-3))
        .collect();
    let mut actual = expected.clone();
    actual[17] = f16::from_bits(actual[17].to_bits() + 1);
    let agreement = compare_f16(&actual, &expected, Scale::Plain)?;
    assert_eq!(agreement.max_ulp, Some(1));
    assert_eq!(agreement.differing, 1);

    let exact = file_with("k_exact", "exact")?.tolerance_for("k_exact")?;
    let verdict = exact.check(&agreement);
    assert!(!verdict.is_ok(), "exact must reject a 1 ulp difference");
    assert!(
        verdict.failures[0].contains("max_ulp"),
        "{:?}",
        verdict.failures
    );

    let rounded = file_with("k_round", "one_rounding")?.tolerance_for("k_round")?;
    assert!(rounded.check(&agreement).is_ok());
    Ok(())
}

#[test]
fn one_rounding_rejects_too_many_differing_elements_and_a_two_ulp_step() -> Result<(), ParityError>
{
    let expected = halves(&[1.0; 1000]);
    let tolerance = file_with("k", "one_rounding")?.tolerance_for("k")?;

    let mut many = expected.clone();
    for value in many.iter_mut().take(5) {
        *value = f16::from_bits(value.to_bits() + 1);
    }
    let verdict = tolerance.check(&compare_f16(&many, &expected, Scale::Plain)?);
    assert!(
        verdict
            .failures
            .iter()
            .any(|f| f.contains("max_differing_fraction"))
    );

    let mut two = expected.clone();
    two[0] = f16::from_bits(two[0].to_bits() + 2);
    let verdict = tolerance.check(&compare_f16(&two, &expected, Scale::Plain)?);
    assert!(verdict.failures.iter().any(|f| f.contains("max_ulp")));
    Ok(())
}

#[test]
fn ulp_distance_counts_representable_steps_across_zero_and_signs() {
    let one = f16::from_f32(1.0);
    assert_eq!(ulp_distance_f16(one, one), 0);
    assert_eq!(ulp_distance_f16(one, f16::from_bits(one.to_bits() + 1)), 1);
    assert_eq!(ulp_distance_f16(f16::from_f32(0.0), f16::from_f32(-0.0)), 0);
    let tiny = f16::from_bits(1);
    assert_eq!(
        ulp_distance_f16(tiny, -tiny),
        2,
        "across zero: one step each side"
    );
    assert_eq!(ulp_distance_f16(f16::MAX, f16::INFINITY), 1);
    assert_eq!(
        ulp_distance_f16(f16::NAN, f16::NAN),
        0,
        "identical bits agree"
    );
    assert_eq!(
        ulp_distance_f16(one, f16::NAN),
        u32::MAX,
        "a NaN never agrees with a number"
    );
}

#[test]
fn fused_and_front_end_classes_use_relative_l2_and_max_abs() -> Result<(), ParityError> {
    let expected: Vec<f32> = (0..1000).map(|i| (i as f32).sin()).collect();
    let near: Vec<f32> = expected.iter().map(|v| v + 1e-4).collect();
    let far: Vec<f32> = expected.iter().map(|v| v + 0.05).collect();

    let fused = file_with("attn", "fused")?.tolerance_for("attn")?;
    assert!(fused.check(&compare_f32(&near, &expected)?).is_ok());
    assert!(!fused.check(&compare_f32(&far, &expected)?).is_ok());

    let mel = file_with("mel", "front_end")?.tolerance_for("mel")?;
    assert!(mel.check(&compare_f32(&near, &expected)?).is_ok());
    let verdict = mel.check(&compare_f32(&far, &expected)?);
    assert!(
        verdict.failures[0].contains("max_abs"),
        "{:?}",
        verdict.failures
    );
    Ok(())
}

#[test]
fn a_tolerance_on_ulps_cannot_judge_f32_data_and_a_nan_never_passes() -> Result<(), ParityError> {
    let exact = file_with("k", "exact")?.tolerance_for("k")?;
    let verdict = exact.check(&compare_f32(&[1.0], &[1.0])?);
    assert!(
        !verdict.is_ok(),
        "an ulp limit needs FP16 data: {:?}",
        verdict.failures
    );

    let fused = file_with("k2", "fused")?.tolerance_for("k2")?;
    assert!(
        !fused
            .check(&compare_f32(&[f32::NAN, 1.0], &[0.5, 1.0])?)
            .is_ok()
    );
    Ok(())
}

#[test]
fn lengths_must_match() {
    assert!(matches!(
        compare_f16(&halves(&[1.0]), &halves(&[1.0, 2.0]), Scale::Plain),
        Err(ParityError::LengthMismatch {
            actual: 1,
            expected: 2
        })
    ));
}

#[test]
fn the_committed_classes_are_the_plans_provisional_ones() -> Result<(), ParityError> {
    let file = ToleranceFile::parse(TOLERANCES)?;
    let exact = file.class("exact")?;
    assert_eq!(exact.max_ulp, Some(0));
    let rounding = file.class("one_rounding")?;
    assert_eq!(
        (rounding.max_ulp, rounding.max_differing_fraction),
        (Some(1), Some(0.0001))
    );
    let accumulation = file.class("accumulation_order")?;
    assert_eq!(accumulation.max_ulp, None);
    assert_eq!(
        (
            accumulation.max_scaled_excess,
            accumulation.max_rel_l2,
            accumulation.max_differing_fraction
        ),
        (Some(9e-5), Some(1.1e-4), Some(0.036))
    );
    assert_eq!(file.class("fused")?.max_rel_l2, Some(0.002));
    assert_eq!(file.class("front_end")?.max_abs, Some(0.001));
    Ok(())
}

#[test]
fn an_unlisted_kernel_has_no_tolerance() -> Result<(), ParityError> {
    let file = ToleranceFile::parse(TOLERANCES)?;
    assert!(matches!(
        file.tolerance_for("wenc_gelu_erf"),
        Err(ParityError::UnknownKernel(_))
    ));
    Ok(())
}

#[test]
fn loosening_a_class_needs_a_reason_and_tightening_does_not() -> Result<(), ParityError> {
    let loose = format!(
        "{TOLERANCES}\n[kernels.k]\nclass = \"accumulation_order\"\nmax_scaled_excess = 1e-4\n"
    );
    assert!(matches!(
        ToleranceFile::parse(&loose),
        Err(ParityError::LooseWithoutReason(_))
    ));

    let reasoned = format!(
        "{TOLERANCES}\n[kernels.k]\nclass = \"accumulation_order\"\nmax_scaled_excess = 1e-4\nreason = \"measured 2 ulp on large-v3 rows, times two\"\n"
    );
    assert_eq!(
        ToleranceFile::parse(&reasoned)?
            .tolerance_for("k")?
            .max_scaled_excess,
        Some(1e-4)
    );

    let tight = format!(
        "{TOLERANCES}\n[kernels.k]\nclass = \"accumulation_order\"\nmax_scaled_excess = 1e-5\n"
    );
    assert_eq!(
        ToleranceFile::parse(&tight)?
            .tolerance_for("k")?
            .max_scaled_excess,
        Some(1e-5)
    );

    let wider = format!("{TOLERANCES}\n[kernels.k]\nclass = \"exact\"\nmax_ulp = 1\n");
    assert!(matches!(
        ToleranceFile::parse(&wider),
        Err(ParityError::LooseWithoutReason(_))
    ));

    let added = format!("{TOLERANCES}\n[kernels.k]\nclass = \"exact\"\nmax_abs = 0.1\n");
    assert_eq!(
        ToleranceFile::parse(&added)?.tolerance_for("k")?.max_abs,
        Some(0.1),
        "an extra limit tightens"
    );
    Ok(())
}

#[test]
fn unknown_classes_and_keys_are_refused() {
    let class = format!("{TOLERANCES}\n[kernels.k]\nclass = \"nope\"\n");
    assert!(matches!(
        ToleranceFile::parse(&class),
        Err(ParityError::UnknownClass { .. })
    ));
    let key = format!("{TOLERANCES}\n[kernels.k]\nclass = \"exact\"\nmax_ulps = 3\n");
    assert!(matches!(
        ToleranceFile::parse(&key),
        Err(ParityError::Toml(_))
    ));
}

#[test]
fn token_edit_distance_on_known_pairs() {
    assert_eq!(token_edit_distance(&[1, 2, 3, 4], &[1, 2, 3, 4]), 0);
    assert_eq!(
        token_edit_distance(&[1, 2, 3, 4], &[1, 3, 4]),
        1,
        "one deletion"
    );
    assert_eq!(
        token_edit_distance(&[1, 2, 3], &[1, 9, 3]),
        1,
        "one substitution"
    );
    assert_eq!(token_edit_distance(&[], &[7, 8]), 2);
    // kitten -> sitting is 3 edits, spelled as token ids
    assert_eq!(
        token_edit_distance(&[1, 2, 3, 3, 4, 5], &[6, 2, 3, 3, 2, 5, 7]),
        3
    );
}

#[test]
fn token_agreement_pools_edits_over_every_reference_token() -> Result<(), ParityError> {
    let reference = vec![vec![1, 2, 3, 4], vec![5, 6], vec![7, 8, 9, 10, 11, 12]];
    let actual = vec![vec![1, 2, 3, 4], vec![5, 9], vec![7, 8, 9, 10, 11]];
    let agreement = compare_tokens(&reference, &actual)?;
    assert_eq!((agreement.windows, agreement.identical_windows), (3, 1));
    assert_eq!((agreement.edits, agreement.reference_tokens), (2, 12));
    assert!((agreement.window_identity() - 1.0 / 3.0).abs() < 1e-12);
    assert!((agreement.token_edit_rate() - 2.0 / 12.0).abs() < 1e-12);
    assert!(matches!(
        compare_tokens(&reference, &actual[..2]),
        Err(ParityError::LengthMismatch {
            actual: 2,
            expected: 3
        })
    ));
    Ok(())
}

fn sample_report(reverse: bool) -> Result<String, ParityError> {
    let mut report = ScoreReport::new("whisper-bench", "ot-whisper");
    let mut metrics = vec![
        ("window_identity", Some(0.97), 20_u64),
        ("token_edit_rate", Some(0.0031415926535), 4000),
        ("empty", None, 0),
    ];
    if reverse {
        metrics.reverse();
    }
    for (name, value, n) in metrics {
        report.metric(name, value, n)?;
    }
    report.to_json()
}

#[test]
fn a_report_is_byte_identical_whatever_the_insertion_order() -> Result<(), ParityError> {
    let first = sample_report(false)?;
    assert_eq!(first, sample_report(true)?);
    assert_eq!(first, sample_report(false)?);
    let doc: serde_json::Value = serde_json::from_str(&first).map_err(ParityError::Json)?;
    assert_eq!(doc["schema"], "ot-parity-score/v1");
    assert_eq!(doc["kind"], "whisper-bench");
    assert_eq!(
        doc["aggregate"]["token_edit_rate"]["value"], 0.003142,
        "rounded to 6 places"
    );
    assert!(doc["aggregate"]["empty"]["value"].is_null());
    assert!(first.ends_with('\n'));
    let keys: Vec<&str> = doc["aggregate"]
        .as_object()
        .into_iter()
        .flat_map(|m| m.keys().map(String::as_str))
        .collect();
    assert_eq!(
        keys,
        ["empty", "token_edit_rate", "window_identity"],
        "sorted"
    );
    Ok(())
}

#[test]
fn a_report_writes_a_non_finite_metric_as_null_and_refuses_a_repeated_name()
-> Result<(), ParityError> {
    let mut report = ScoreReport::new("whisper-bench", "ot-whisper");
    report.metric("bad", Some(f64::NAN), 1)?;
    let doc: serde_json::Value =
        serde_json::from_str(&report.to_json()?).map_err(ParityError::Json)?;
    assert!(
        doc["aggregate"]["bad"]["value"].is_null(),
        "the gate refuses null, it never passes it"
    );
    report.metric("x", Some(1.0), 1)?;
    assert!(matches!(
        report.metric("x", Some(2.0), 1),
        Err(ParityError::DuplicateMetric(_))
    ));
    Ok(())
}

#[test]
fn agreements_become_gateable_metrics() -> Result<(), ParityError> {
    let agreement = Agreement {
        n: 1000,
        max_ulp: Some(2),
        max_scaled_excess: None,
        differing: 10,
        rel_l2: 1e-3,
        max_abs: 0.5,
    };
    let mut report = ScoreReport::new("whisper-bench", "ot-whisper");
    report.add_agreement(&agreement)?;
    report.add_token_agreement(&compare_tokens(&[vec![1, 2]], &[vec![1, 2]])?)?;
    let doc: serde_json::Value =
        serde_json::from_str(&report.to_json()?).map_err(ParityError::Json)?;
    for name in [
        "max_ulp",
        "differing_fraction",
        "rel_l2",
        "max_abs",
        "window_identity",
        "token_edit_rate",
    ] {
        assert!(doc["aggregate"][name]["value"].is_number(), "{name}");
    }
    assert_eq!(doc["aggregate"]["differing_fraction"]["value"], 0.01);
    Ok(())
}

fn word(w: &str, start: f64, end: f64) -> HypothesisWord {
    HypothesisWord {
        w: w.to_owned(),
        start,
        end,
        speaker: None,
        p: Some(0.9),
    }
}

fn hypothesis(recording: &str, words: Vec<HypothesisWord>) -> Hypothesis {
    Hypothesis {
        recording_id: recording.to_owned(),
        system: "ot-whisper-turbo-beam5".to_owned(),
        system_meta: [("beam".to_owned(), serde_json::json!(5))].into(),
        audio_sha256: Some("ab".repeat(32)),
        duration_s: Some(12.5),
        words,
    }
}

#[test]
fn a_hypothesis_is_written_under_system_and_recording_in_the_scorers_schema()
-> Result<(), ParityError> {
    let dir = tempfile::tempdir().map_err(|e| ParityError::Io {
        path: "tempdir".into(),
        source: e,
    })?;
    let path = hypothesis(
        "ES2011a",
        vec![word("hello", 0.0, 0.4), word("world", 0.5, 0.9)],
    )
    .write_to(dir.path())?;
    assert_eq!(
        path,
        dir.path()
            .join("ot-whisper-turbo-beam5")
            .join("ES2011a.json")
    );
    let doc: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(&path).map_err(
        |e| ParityError::Io {
            path: path.clone(),
            source: e,
        },
    )?)
    .map_err(ParityError::Json)?;
    assert_eq!(doc["schema"], "ot-parity-hyp/v1");
    assert_eq!(doc["words"][1]["w"], "world");
    assert!(doc["words"][0]["speaker"].is_null());
    assert_eq!(doc["turns"], serde_json::json!([]));
    assert_eq!(doc["system_meta"]["beam"], 5);
    Ok(())
}

#[test]
fn a_hypothesis_refuses_what_the_scorer_would_reject_or_an_escaping_path() {
    let bad_order = hypothesis("r", vec![word("a", 1.0, 0.5)]);
    assert!(matches!(
        bad_order.to_json(),
        Err(ParityError::BadWord { index: 0, .. })
    ));
    let not_finite = hypothesis("r", vec![word("a", f64::NAN, 1.0)]);
    assert!(matches!(
        not_finite.to_json(),
        Err(ParityError::BadWord { index: 0, .. })
    ));
    for id in ["../x", "a/b", "", "."] {
        assert!(
            matches!(
                hypothesis(id, vec![]).to_json(),
                Err(ParityError::BadRecordingId(_))
            ),
            "{id:?}"
        );
    }
}

/// The report the Python gate tests read: `scripts/bench/parity_gate.py --key-prefix wn.token_tf.o200.`
/// accepts this exact file (backend/tests/unit/tooling/test_wn_oracle_scripts.py).
fn gate_fixture_report() -> Result<String, ParityError> {
    let reference: Vec<Vec<i32>> = (0..40).map(|w| (0..100 + w).collect()).collect();
    let mut actual = reference.clone();
    actual[3][10] = -1; // one window differs by one substitution
    let mut report = ScoreReport::new("whisper-bench", "ot-whisper-turbo");
    report.add_token_agreement(&compare_tokens(&reference, &actual)?)?;
    report.to_json()
}

#[test]
fn the_report_the_python_gate_reads_is_the_one_this_writer_produces() -> Result<(), ParityError> {
    let path =
        std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/score_tokens.json");
    let produced = gate_fixture_report()?;
    if std::env::var_os("OT_WHISPER_UPDATE_FIXTURES").is_some() {
        std::fs::write(&path, &produced).map_err(|source| ParityError::Io {
            path: path.clone(),
            source,
        })?;
    }
    let committed =
        std::fs::read_to_string(&path).map_err(|source| ParityError::Io { path, source })?;
    assert_eq!(
        produced, committed,
        "rerun with OT_WHISPER_UPDATE_FIXTURES=1 if the writer changed on purpose"
    );
    Ok(())
}
