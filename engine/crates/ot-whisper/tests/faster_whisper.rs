//! The host-side rules replay faster-whisper 1.2.1's own functions.
//!
//! Fixture: `tests/fixtures/faster_whisper_search.json`, written by
//! `scripts/bench/wn_oracle/search_semantics_faster_whisper.py`, which calls faster-whisper's code with
//! scripted inputs (no model). Numbers must agree to the bit: they are the same `f64` operations.

use ot_whisper::search::hallucination::{self, SeekContext, Word, WordSegment};
use ot_whisper::search::{
    Attempt, DecodeOptions, FallbackOptions, FallbackPlan, Next, Quality, WindowSpan, avg_logprob,
    compression_ratio, py_strip, split_by_timestamps,
};
use serde::Deserialize;
use serde_json::Value;

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

#[derive(Deserialize)]
struct Fixture {
    defaults: Defaults,
    compression: Vec<CompressionCase>,
    fallback: Vec<FallbackCase>,
    segments: Vec<SegmentsCase>,
    hallucination: Vec<HallucinationCase>,
}

#[derive(Deserialize, Debug)]
struct HallucinationCase {
    window_seek: i64,
    split_seek: i64,
    single_timestamp_ending: bool,
    time_offset: f64,
    segment_duration: f64,
    window_end_time: f64,
    content_duration: f64,
    content_frames: i64,
    threshold: f64,
    segments: Vec<FwWordSegment>,
    yielded: Vec<[f64; 2]>,
    next_seek: Option<i64>,
}

#[derive(Deserialize, Debug)]
struct FwWordSegment {
    start: f64,
    end: f64,
    words: Vec<FwWord>,
}

#[derive(Deserialize, Debug)]
struct FwWord {
    word: String,
    start: f64,
    end: f64,
    probability: f64,
}

#[derive(Deserialize, Debug)]
struct SegmentsCase {
    tokens: Vec<u32>,
    time_offset: f64,
    segment_size: i64,
    segment_duration: f64,
    seek: i64,
    segments: Vec<FwSegment>,
    new_seek: i64,
    single_timestamp_ending: bool,
}

#[derive(Deserialize, Debug)]
struct FwSegment {
    start: f64,
    end: f64,
    tokens: Vec<u32>,
}

#[derive(Deserialize)]
struct Defaults {
    sequential: Value,
    batched: Value,
}

#[derive(Deserialize)]
struct CompressionCase {
    text: String,
    ratio: f64,
    stripped: String,
}

#[derive(Deserialize, Debug)]
struct FallbackCase {
    options: FwOptions,
    attempts: Vec<FwAttempt>,
    calls: Vec<Value>,
    kept_attempt: usize,
    kept_avg_logprob: Value,
    kept_temperature: f64,
    kept_compression_ratio: f64,
}

#[derive(Deserialize, Debug)]
struct FwOptions {
    temperatures: Vec<f64>,
    best_of: u32,
    beam_size: u32,
    patience: f64,
    length_penalty: f64,
    compression_ratio_threshold: Option<f64>,
    log_prob_threshold: Option<f64>,
    no_speech_threshold: Option<f64>,
}

#[derive(Deserialize, Debug)]
struct FwAttempt {
    length: usize,
    score: Value,
    no_speech_prob: f32,
    text: String,
}

fn fixture() -> TestResult<Fixture> {
    Ok(serde_json::from_str(include_str!(
        "fixtures/faster_whisper_search.json"
    ))?)
}

/// A JSON number, or one of the strings the generator writes for non-finite values.
fn number(value: &Value) -> TestResult<f64> {
    match value {
        Value::Number(n) => n.as_f64().ok_or_else(|| "not an f64".into()),
        Value::String(s) if s == "-inf" => Ok(f64::NEG_INFINITY),
        Value::String(s) if s == "inf" => Ok(f64::INFINITY),
        Value::String(s) if s == "nan" => Ok(f64::NAN),
        other => Err(format!("not a number: {other}").into()),
    }
}

fn same(a: f64, b: f64) -> bool {
    a.to_bits() == b.to_bits() || (a.is_nan() && b.is_nan())
}

#[test]
fn batched_defaults_are_what_v070_runs() -> TestResult {
    let defaults = fixture()?.defaults;
    let b = &defaults.batched;
    let ours = DecodeOptions::faster_whisper_batched(Vec::new());
    assert_eq!(b["beam_size"], u64::from(ours.beam_size));
    assert_eq!(number(&b["patience"])?, ours.patience);
    assert_eq!(number(&b["length_penalty"])?, ours.length_penalty);
    assert_eq!(number(&b["repetition_penalty"])?, ours.repetition_penalty);
    assert_eq!(
        b["no_repeat_ngram_size"],
        u64::from(ours.no_repeat_ngram_size)
    );
    assert_eq!(b["suppress_blank"], ours.suppress_blank);
    assert!(b["max_new_tokens"].is_null() && ours.max_new_tokens.is_none());
    assert!(b["prefix"].is_null() && ours.prefix.is_empty());
    // The batched pipeline decodes at temperature[:1] == [0.0] and sets the hallucination
    // threshold to None whatever is passed (transcribe.py:519-552): no fallback, no rule.
    assert_eq!(number(&b["temperature"][0])?, 0.0);
    assert!(ours.fallback.is_none() && ours.hallucination_silence_threshold.is_none());
    Ok(())
}

#[test]
fn fallback_defaults_are_faster_whisper_s() -> TestResult {
    let defaults = fixture()?.defaults;
    let s = &defaults.sequential;
    let ours = FallbackOptions::faster_whisper_defaults();
    let temperatures: Vec<f64> = s["temperature"]
        .as_array()
        .ok_or("temperature list")?
        .iter()
        .map(number)
        .collect::<TestResult<_>>()?;
    assert_eq!(temperatures, ours.temperatures);
    assert_eq!(s["best_of"], u64::from(ours.best_of));
    assert_eq!(
        Some(number(&s["compression_ratio_threshold"])?),
        ours.compression_ratio_threshold
    );
    assert_eq!(
        Some(number(&s["log_prob_threshold"])?),
        ours.log_prob_threshold
    );
    assert_eq!(
        Some(number(&s["no_speech_threshold"])?),
        ours.no_speech_threshold
    );
    Ok(())
}

#[test]
fn compression_ratio_and_strip_equal_python() -> TestResult {
    let cases = fixture()?.compression;
    assert_eq!(cases.len(), 200);
    for case in &cases {
        assert_eq!(py_strip(&case.text), case.stripped, "{:?}", case.text);
        let ratio = compression_ratio(&case.text);
        assert!(
            same(ratio, case.ratio),
            "{:?}: {ratio} vs {}",
            case.text,
            case.ratio
        );
    }
    Ok(())
}

fn decode_options(o: &FwOptions) -> DecodeOptions {
    DecodeOptions {
        beam_size: o.beam_size,
        patience: o.patience,
        length_penalty: o.length_penalty,
        fallback: Some(FallbackOptions {
            temperatures: o.temperatures.clone(),
            best_of: o.best_of,
            compression_ratio_threshold: o.compression_ratio_threshold,
            log_prob_threshold: o.log_prob_threshold,
            no_speech_threshold: o.no_speech_threshold,
        }),
        ..DecodeOptions::faster_whisper_batched(Vec::new())
    }
}

/// The attempt must be the call faster-whisper made to CTranslate2.
fn assert_attempt_is_call(attempt: Attempt, call: &Value) -> TestResult {
    match attempt {
        Attempt::Beam { width, patience } => {
            assert_eq!(call["beam_size"], u64::from(width));
            assert_eq!(number(&call["patience"])?, patience);
            assert!(call["sampling_temperature"].is_null());
        }
        Attempt::Sample {
            temperature,
            best_of,
        } => {
            assert_eq!(call["beam_size"], 1);
            assert_eq!(call["num_hypotheses"], u64::from(best_of));
            assert_eq!(call["sampling_topk"], 0);
            assert_eq!(number(&call["sampling_temperature"])?, temperature);
        }
    }
    Ok(())
}

#[test]
fn temperature_fallback_matches_generate_with_fallback() -> TestResult {
    let cases = fixture()?.fallback;
    assert_eq!(cases.len(), 250);
    let mut retried = 0;
    for case in &cases {
        let options = decode_options(&case.options);
        options.validate()?;
        let mut plan = FallbackPlan::new(&options);
        let mut attempt = plan.first();
        let mut qualities = Vec::new();
        let kept = loop {
            let index = qualities.len();
            assert_attempt_is_call(attempt, &case.calls[index])?;
            let tried = &case.attempts[index];
            #[expect(clippy::cast_possible_truncation, reason = "the scores are f32 values")]
            let score = number(&tried.score)? as f32;
            let avg = avg_logprob(score, tried.length, case.options.length_penalty);
            let quality = Quality::of_attempt(avg, &tried.text, tried.no_speech_prob);
            qualities.push(quality);
            match plan.record(quality) {
                Next::Retry(next) => attempt = next,
                Next::Keep {
                    attempt,
                    temperature,
                } => break (attempt, temperature),
            }
        };
        retried += usize::from(qualities.len() > 1);
        assert_eq!(qualities.len(), case.calls.len(), "{case:?}");
        assert_eq!(kept.0, case.kept_attempt, "{case:?}");
        assert_eq!(kept.1, case.kept_temperature, "{case:?}");
        let quality = qualities[kept.0];
        assert!(
            same(quality.avg_logprob, number(&case.kept_avg_logprob)?),
            "{case:?}"
        );
        assert!(
            same(quality.compression_ratio, case.kept_compression_ratio),
            "{case:?}"
        );
    }
    assert!(retried >= 50, "only {retried} cases fell back");
    Ok(())
}

#[test]
fn segment_splitting_matches_split_segments_by_timestamps() -> TestResult {
    const TIMESTAMP_BEGIN: u32 = 50365;
    let cases = fixture()?.segments;
    assert_eq!(cases.len(), 300);
    for case in &cases {
        let span = WindowSpan {
            time_offset: case.time_offset,
            segment_size: case.segment_size,
            segment_duration: case.segment_duration,
            seek: case.seek,
        };
        let split = split_by_timestamps(&case.tokens, TIMESTAMP_BEGIN, span);
        assert_eq!(split.seek, case.new_seek, "{case:?}");
        assert_eq!(split.single_timestamp_ending, case.single_timestamp_ending);
        assert_eq!(split.segments.len(), case.segments.len(), "{case:?}");
        for (ours, theirs) in split.segments.iter().zip(&case.segments) {
            assert!(same(ours.start, theirs.start), "{case:?}");
            assert!(same(ours.end, theirs.end), "{case:?}");
            assert_eq!(ours.tokens, theirs.tokens);
        }
    }
    Ok(())
}

#[test]
fn hallucination_rule_matches_generate_segments() -> TestResult {
    let cases = fixture()?.hallucination;
    assert_eq!(cases.len(), 400);
    let (mut skipped, mut cut) = (0, 0);
    for case in &cases {
        let segments: Vec<WordSegment> = case
            .segments
            .iter()
            .map(|s| WordSegment {
                start: s.start,
                end: s.end,
                words: s
                    .words
                    .iter()
                    .map(|w| Word {
                        word: w.word.clone(),
                        start: w.start,
                        end: w.end,
                        probability: w.probability,
                    })
                    .collect(),
            })
            .collect();
        let ctx = SeekContext {
            window_seek: case.window_seek,
            split_seek: case.split_seek,
            single_timestamp_ending: case.single_timestamp_ending,
            time_offset: case.time_offset,
            segment_duration: case.segment_duration,
            window_end_time: case.window_end_time,
            last_speech_timestamp: 0.0,
            content_duration: case.content_duration,
            content_frames: case.content_frames,
        };
        let outcome = hallucination::apply(&segments, &ctx, case.threshold);
        // generate_segments yields the kept segments, minus empty ones (start == end).
        let kept: Vec<[f64; 2]> = segments[..outcome.keep]
            .iter()
            .filter(|s| !same(s.start, s.end))
            .map(|s| [s.start, s.end])
            .collect();
        assert_eq!(kept, case.yielded, "{case:?} {outcome:?}");
        match case.next_seek {
            Some(seek) => assert_eq!(outcome.seek, seek, "{case:?} {outcome:?}"),
            None => assert!(outcome.seek >= case.content_frames, "{case:?} {outcome:?}"),
        }
        skipped += usize::from(outcome.skipped);
        cut += usize::from(!outcome.skipped && outcome.keep < segments.len());
    }
    assert!(skipped >= 20 && cut >= 10, "skipped {skipped}, cut {cut}");
    Ok(())
}
