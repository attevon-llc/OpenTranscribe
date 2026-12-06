//! The shared Whisper word module against faster-whisper 1.2.1's own functions.
//!
//! `fixtures/fw_words/words.json` and `speech_map.json` were written by
//! `tools/engine-spikes/whisper-native/py/make_fixtures.py`, which runs faster-whisper's
//! `find_alignment`, `add_word_timestamps`, `merge_punctuations` and `SpeechTimestampsMap` with
//! CTranslate2's `align` and the tokenizer replaced by planted values: 40 batches of windows,
//! slow-speech and segment-start cases included.

use std::path::Path;

use ot_engine_asr::whisper::words::np_round2;
use ot_engine_asr::whisper::{
    APPEND_PUNCTUATIONS, Alignment, PREPEND_PUNCTUATIONS, SpeechTimestampsMap, Subsegment,
    TimedWord, WindowSegments, WordTiming, add_word_timestamps, merge_punctuations, word_timings,
};
use serde::Deserialize;

type Res<T = ()> = Result<T, Box<dyn std::error::Error>>;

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
struct ExpectedWord {
    word: String,
    start: f64,
    end: f64,
}

#[derive(Deserialize)]
struct Segment {
    start: f64,
    end: f64,
    words: Vec<ExpectedWord>,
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
struct WordsFixture {
    eot: u32,
    batches: Vec<Batch>,
    merge: Vec<Merge>,
}

#[derive(Deserialize)]
struct Chunk {
    start: u64,
    end: u64,
}

#[derive(Deserialize)]
struct Restore {
    time: f64,
    is_end: bool,
    index: usize,
    original: f64,
}

#[derive(Deserialize)]
struct MapCase {
    speech_chunks: Vec<Chunk>,
    restore: Vec<Restore>,
}

fn read<T: for<'de> Deserialize<'de>>(name: &str) -> Res<T> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/fw_words")
        .join(name);
    Ok(serde_json::from_str(&std::fs::read_to_string(path)?)?)
}

fn close(a: f64, b: f64, tol: f64) -> bool {
    (a.is_nan() && b.is_nan()) || (a - b).abs() <= tol
}

/// The window's planted DTW path in the `Alignment` shape both runtimes produce.
fn alignment(w: &Window) -> Res<Alignment> {
    let pairs = w
        .text_indices
        .iter()
        .zip(&w.time_indices)
        .map(|(i, j)| Ok((u32::try_from(*i)?, u32::try_from(*j)?)))
        .collect::<Res<Vec<_>>>()?;
    Ok(Alignment {
        pairs,
        text_token_probs: w.probs.clone(),
    })
}

fn timings(w: &Window) -> Res<Vec<WordTiming>> {
    Ok(word_timings(&w.words, &w.word_tokens, &alignment(w)?))
}

#[test]
fn grouping_matches_find_alignment() -> Res {
    let f: WordsFixture = read("words.json")?;
    let mut n = 0;
    for (b, batch) in f.batches.iter().enumerate() {
        for (k, w) in batch.windows.iter().enumerate() {
            let got = timings(w)?;
            assert_eq!(got.len(), w.expected_timings.len(), "batch {b} window {k}");
            for (g, e) in got.iter().zip(&w.expected_timings) {
                assert_eq!((&g.word, &g.tokens), (&e.word, &e.tokens));
                assert!(close(g.start, e.start, 1e-12) && close(g.end, e.end, 1e-12));
                // The fixture's probabilities are f64 means of values held here as f32.
                assert!(close(g.probability, e.probability, 1e-6));
                n += 1;
            }
        }
    }
    assert!(n > 100, "only {n} words exercised");
    Ok(())
}

#[test]
fn word_timestamps_match_faster_whisper() -> Res {
    let f: WordsFixture = read("words.json")?;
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
                    words: Vec::new(),
                }],
            })
            .collect();
        let alignments = batch.windows.iter().map(timings).collect::<Res<_>>()?;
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
    Ok(())
}

#[test]
fn merge_matches_faster_whisper() -> Res {
    let f: WordsFixture = read("words.json")?;
    for (k, m) in f.merge.iter().enumerate() {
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
    Ok(())
}

#[test]
fn rounding_is_numpys() {
    // rint(x * 100) / 100, ties to even on the scaled value.
    assert_eq!(np_round2(0.125), 0.12);
    assert_eq!(np_round2(0.135), 0.14);
    assert_eq!(np_round2(1.005), 1.0);
}

#[test]
fn restore_matches_speech_timestamps_map() -> Res {
    let cases: Vec<MapCase> = read("speech_map.json")?;
    let mut checked = 0;
    for (k, c) in cases.iter().enumerate() {
        let chunks: Vec<[u64; 2]> = c.speech_chunks.iter().map(|s| [s.start, s.end]).collect();
        let m = SpeechTimestampsMap::new(&chunks);
        for r in &c.restore {
            let i = m.chunk_index(r.time, r.is_end);
            assert_eq!(i, r.index, "case {k} time {}", r.time);
            assert_eq!(
                m.original_time(r.time, i),
                r.original,
                "case {k} time {}",
                r.time
            );
            checked += 1;
        }
    }
    assert!(checked > 100, "only {checked} restores exercised");
    Ok(())
}

#[test]
fn touching_chunks_map_as_one() {
    // A window dump merges chunks that touch; the silence before each is the same either way.
    let apart = SpeechTimestampsMap::new(&[[16_000, 32_000], [32_000, 48_000], [80_000, 96_000]]);
    let merged = SpeechTimestampsMap::new(&[[16_000, 48_000], [80_000, 96_000]]);
    for t in [0.0, 0.5, 1.0, 1.5, 2.0, 2.4, 2.9] {
        let mut a = [TimedWord {
            word: "w".into(),
            start: t,
            end: t + 0.1,
            probability: 1.0,
        }];
        let mut b = a.clone();
        apart.restore_words(&mut a);
        merged.restore_words(&mut b);
        assert_eq!(a, b, "time {t}");
    }
}
