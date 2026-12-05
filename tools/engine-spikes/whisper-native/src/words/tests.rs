//! Checks against `tests/fixtures/words.json`, written by `py/make_fixtures.py` from
//! faster-whisper's own `find_alignment`, `add_word_timestamps` and `merge_punctuations`

use serde::Deserialize;

use super::*;

#[derive(Deserialize)]
struct Timing {
    word: String,
    tokens: Vec<u32>,
    start: f64,
    end: f64,
    probability: f64,
}

#[derive(Deserialize)]
struct Window {
    words: Vec<String>,
    word_tokens: Vec<Vec<u32>>,
    probs: Vec<f32>,
    text_indices: Vec<i64>,
    time_indices: Vec<i64>,
    expected_timings: Vec<Timing>,
    seek: i64,
    offset: f64,
    sub_start: f64,
    duration: f64,
    tokens: Vec<u32>,
}

#[derive(Deserialize)]
struct Segment {
    start: f64,
    end: f64,
    words: Vec<Word>,
}

#[derive(Deserialize)]
struct Batch {
    last_speech_timestamp: f64,
    windows: Vec<Window>,
    new_last_speech_timestamp: f64,
    segments: Vec<Vec<Segment>>,
}

#[derive(Deserialize)]
struct MergeWord {
    word: String,
    tokens: Vec<u32>,
}

#[derive(Deserialize)]
struct Merge {
    input: Vec<MergeWord>,
    output: Vec<MergeWord>,
}

#[derive(Deserialize)]
struct Fixture {
    eot: u32,
    batches: Vec<Batch>,
    merge: Vec<Merge>,
}

fn fixture() -> Fixture {
    let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/words.json");
    crate::error::read_json(&p).expect("tests/fixtures/words.json")
}

fn close(a: f64, b: f64, tol: f64) -> bool {
    (a.is_nan() && b.is_nan()) || (a - b).abs() <= tol
}

fn timings(w: &Window) -> Vec<WordTiming> {
    let a = Alignment {
        text_indices: w.text_indices.clone(),
        time_indices: w.time_indices.clone(),
    };
    word_timings(&w.words, &w.word_tokens, &a, &w.probs)
}

#[test]
fn grouping_matches_find_alignment() {
    let f = fixture();
    let mut n = 0;
    for (b, batch) in f.batches.iter().enumerate() {
        for (k, w) in batch.windows.iter().enumerate() {
            let got = timings(w);
            assert_eq!(got.len(), w.expected_timings.len(), "batch {b} window {k}");
            for (g, e) in got.iter().zip(&w.expected_timings) {
                assert_eq!((&g.word, &g.tokens), (&e.word, &e.tokens));
                assert!(close(g.start, e.start, 1e-12) && close(g.end, e.end, 1e-12));
                // the fixture's probabilities are f64 means of values we hold as f32
                assert!(close(g.probability, e.probability, 1e-6));
                n += 1;
            }
        }
    }
    assert!(n > 100, "only {n} words exercised");
}

#[test]
fn word_timestamps_match_faster_whisper() {
    let f = fixture();
    let mut words_checked = 0;
    for (b, batch) in f.batches.iter().enumerate() {
        let mut segments: Vec<WindowSegments> = batch
            .windows
            .iter()
            .map(|w| WindowSegments {
                seek: w.seek,
                subsegments: vec![Subsegment {
                    start: w.sub_start,
                    end: w.offset + w.duration,
                    tokens: w.tokens.clone(),
                    words: vec![],
                }],
            })
            .collect();
        let alignments = batch.windows.iter().map(timings).collect();
        let last = add_word_timestamps(
            &mut segments,
            alignments,
            f.eot,
            batch.last_speech_timestamp,
        );
        assert!(
            close(last, batch.new_last_speech_timestamp, 1e-9),
            "batch {b}: last speech {last} vs {}",
            batch.new_last_speech_timestamp
        );
        for (k, (ours, theirs)) in segments.iter().zip(&batch.segments).enumerate() {
            for (s, e) in ours.subsegments.iter().zip(theirs) {
                assert!(close(s.start, e.start, 1e-9), "batch {b} window {k} start");
                assert!(close(s.end, e.end, 1e-9), "batch {b} window {k} end");
                assert_eq!(s.words.len(), e.words.len(), "batch {b} window {k} words");
                for (g, w) in s.words.iter().zip(&e.words) {
                    assert_eq!(g.word, w.word, "batch {b} window {k}");
                    assert!(
                        close(g.start, w.start, 1e-9) && close(g.end, w.end, 1e-9),
                        "batch {b} window {k} {:?}: ours {}-{}, faster-whisper {}-{}",
                        g.word,
                        g.start,
                        g.end,
                        w.start,
                        w.end
                    );
                    words_checked += 1;
                }
            }
        }
    }
    assert!(words_checked > 100, "only {words_checked} words exercised");
}

#[test]
fn merge_matches_faster_whisper() {
    for (k, m) in fixture().merge.iter().enumerate() {
        let mut a: Vec<WordTiming> = m
            .input
            .iter()
            .map(|w| WordTiming {
                word: w.word.clone(),
                tokens: w.tokens.clone(),
                start: 0.0,
                end: 0.0,
                probability: 0.0,
            })
            .collect();
        merge_punctuations(&mut a, PREPEND_PUNCTUATIONS, APPEND_PUNCTUATIONS);
        let got: Vec<(&str, &[u32])> = a.iter().map(|w| (w.word.as_str(), &w.tokens[..])).collect();
        let want: Vec<(&str, &[u32])> = m
            .output
            .iter()
            .map(|w| (w.word.as_str(), &w.tokens[..]))
            .collect();
        assert_eq!(got, want, "case {k}");
    }
}

#[test]
fn numpy_rounding() {
    // rint(x * 100) / 100, ties to even on the scaled value
    assert_eq!(np_round2(0.125), 0.12);
    assert_eq!(np_round2(0.135), 0.14);
    assert_eq!(np_round2(1.005), 1.0);
}
