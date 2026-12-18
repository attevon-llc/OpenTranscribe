//! Whisper's window planner against faster-whisper 1.2.1's own `get_speech_timestamps` (with the
//! 30 s maximum) and `collect_chunks`.
//!
//! `fixtures/whisper_windows.json` was written by
//! `scripts/engine/fixtures/record_whisper_windows.py` from the real Silero probabilities of the
//! engine VAD fixture, laid out as speech runs longer than a window: four parameter sets, the
//! v0.7.0 app's and the batched pipeline's default among them.

use std::ops::Range;
use std::path::Path;

use ot_engine_asr::WindowPlanner;
use ot_engine_asr::types::WindowSpec;
use ot_engine_asr::whisper::plan::{
    SpeechRules, WhisperPlanner, collect_windows, speech_chunks, speech_offsets,
};
use ot_engine_vad::VadFrames;
use serde::Deserialize;

type Res<T = ()> = Result<T, Box<dyn std::error::Error>>;

#[derive(Deserialize)]
struct Params {
    threshold: f32,
    neg_threshold: Option<f32>,
    min_speech_ms: u32,
    min_silence_ms: u32,
    speech_pad_ms: u32,
}

#[derive(Deserialize)]
struct Case {
    params: Params,
    chunks: Vec<[u64; 2]>,
    windows: Vec<Vec<[u64; 2]>>,
}

#[derive(Deserialize)]
struct Fixture {
    audio_samples: u64,
    probs: Vec<f32>,
    cases: Vec<Case>,
}

fn fixture() -> Res<Fixture> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/whisper_windows.json");
    Ok(serde_json::from_str(&std::fs::read_to_string(path)?)?)
}

fn rules(p: &Params) -> SpeechRules {
    SpeechRules {
        threshold: p.threshold,
        neg_threshold: p.neg_threshold,
        min_speech_ms: p.min_speech_ms,
        min_silence_ms: p.min_silence_ms,
        speech_pad_ms: p.speech_pad_ms,
        max_speech_s: 30,
    }
}

fn ranges(pairs: &[[u64; 2]]) -> Vec<Range<u64>> {
    pairs.iter().map(|[a, b]| *a..*b).collect()
}

#[test]
fn speech_chunks_and_windows_equal_faster_whisper() -> Res {
    let f = fixture()?;
    for (k, case) in f.cases.iter().enumerate() {
        let chunks = speech_chunks(&f.probs, f.audio_samples, &rules(&case.params));
        assert_eq!(chunks, ranges(&case.chunks), "case {k}: chunks");
        let windows = collect_windows(&chunks);
        let got: Vec<Vec<Range<u64>>> = windows.iter().map(|w| w.spans.clone()).collect();
        let want: Vec<Vec<Range<u64>>> = case.windows.iter().map(|w| ranges(w)).collect();
        assert_eq!(got, want, "case {k}: windows");
        let indices: Vec<u32> = windows.iter().map(|w| w.index).collect();
        assert_eq!(indices, (0..windows.len() as u32).collect::<Vec<_>>());
        assert!(windows.iter().all(|w| w.samples() <= 480_000), "case {k}");
    }
    Ok(())
}

/// The windows a planner hands out when the scan grows by `block` frames at a time, and how many
/// of them came before the scan was complete.
fn incremental(
    probs: &[f32],
    audio: u64,
    rules: SpeechRules,
    block: usize,
) -> (Vec<WindowSpec>, usize) {
    let mut planner = WhisperPlanner::new(rules);
    let mut out = Vec::new();
    let mut seen = 0;
    while seen < probs.len() {
        seen = (seen + block).min(probs.len());
        let complete = seen == probs.len();
        let samples = if complete { audio } else { seen as u64 * 512 };
        let frames = VadFrames::from_parts(probs[..seen].to_vec(), samples, complete);
        let early = out.len();
        out.extend(planner.push(&frames, samples));
        if complete {
            out.extend(planner.finish(audio));
            return (out, early);
        }
    }
    (out, 0)
}

/// Probabilities of a long synthetic meeting: speech runs of 0.3 to 75 s (some longer than a
/// window, so the 30 s split runs), pauses of 50 ms to 6 s (some under the 98 ms split pause,
/// some under the silence rule), and values near both thresholds.
fn meeting(frames: usize) -> Vec<f32> {
    let mut state = 0x2545_f491_4f6c_dd1du64;
    let mut next = move || {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        state
    };
    let mut probs = Vec::with_capacity(frames);
    while probs.len() < frames {
        let speech = 10 + (next() % 2_340) as usize;
        for _ in 0..speech {
            let r = next() % 100;
            probs.push(if r < 4 {
                0.36
            } else if r < 8 {
                0.5
            } else {
                0.9
            });
        }
        let pause = 2 + (next() % 190) as usize;
        for _ in 0..pause {
            probs.push(if next() % 9 == 0 { 0.49 } else { 0.05 });
        }
    }
    probs.truncate(frames);
    probs
}

#[test]
fn windows_planned_as_the_scan_grows_equal_the_whole_recordings_plan() -> Res {
    // The fixture's four rule sets, then a 20-minute synthetic meeting under the app's rules and
    // the batched default, at block sizes from one frame to a scan's 2048.
    let f = fixture()?;
    for (k, case) in f.cases.iter().enumerate() {
        let whole = collect_windows(&speech_chunks(
            &f.probs,
            f.audio_samples,
            &rules(&case.params),
        ));
        for block in [1, 13, 100, 2048] {
            let (got, early) = incremental(&f.probs, f.audio_samples, rules(&case.params), block);
            assert_eq!(got, whole, "case {k}, blocks of {block}");
            // The native backend's open job takes its last window with the seal.
            assert!(
                got.is_empty() || early < got.len(),
                "case {k}, blocks of {block}: the last window comes with the complete scan"
            );
        }
    }
    let probs = meeting(37_500);
    let audio = probs.len() as u64 * 512 - 300;
    for min_silence_ms in [2000, 160] {
        let rules = SpeechRules {
            threshold: 0.5,
            neg_threshold: None,
            min_speech_ms: 250,
            min_silence_ms,
            speech_pad_ms: 400,
            max_speech_s: 30,
        };
        let whole = collect_windows(&speech_chunks(&probs, audio, &rules));
        assert!(whole.len() > 20, "{} windows", whole.len());
        for block in [97, 512, 2048, 5000] {
            let (got, early) = incremental(&probs, audio, rules, block);
            assert_eq!(got, whole, "silence {min_silence_ms} ms, blocks of {block}");
            assert!(
                early < got.len(),
                "the last window comes with the complete scan"
            );
            assert!(
                early * 4 >= whole.len() * 3,
                "only {early} of {} windows before the scan ended (blocks of {block})",
                whole.len()
            );
        }
    }
    Ok(())
}

#[test]
fn the_planner_hands_out_each_window_once() -> Res {
    let f = fixture()?;
    let case = &f.cases[0];
    let whole = collect_windows(&speech_chunks(
        &f.probs,
        f.audio_samples,
        &rules(&case.params),
    ));
    let mut planner = WhisperPlanner::new(rules(&case.params));
    let half = f.probs.len() / 2;
    let partial = VadFrames::from_parts(f.probs[..half].to_vec(), half as u64 * 512, false);
    let mut windows = planner.push(&partial, f.audio_samples);
    assert_eq!(
        windows[..],
        whole[..windows.len()],
        "an early window is not final"
    );
    let full = VadFrames::from_parts(f.probs.clone(), f.audio_samples, true);
    windows.extend(planner.push(&full, f.audio_samples));
    assert_eq!(windows.len(), case.windows.len());
    assert!(planner.finish(f.audio_samples).is_empty(), "planned twice");
    let offsets = speech_offsets(&windows);
    let mut total = 0.0;
    for ((offset, duration), w) in offsets.iter().zip(&windows) {
        assert!((offset - total).abs() < 1e-9);
        assert!((duration - w.samples() as f64 / 16_000.0).abs() < 1e-9);
        total += duration;
    }
    Ok(())
}

#[test]
fn a_planner_that_never_saw_the_end_plans_from_its_last_frames() -> Res {
    let f = fixture()?;
    let mut planner = WhisperPlanner::new(rules(&f.cases[1].params));
    let frames = VadFrames::from_parts(f.probs.clone(), f.audio_samples, false);
    let early = planner.push(&frames, f.audio_samples).len();
    assert_eq!(
        early + planner.finish(f.audio_samples).len(),
        f.cases[1].windows.len()
    );
    Ok(())
}

#[test]
fn silence_gives_no_window() {
    let silent = vec![0.01_f32; 400];
    let rules = SpeechRules {
        threshold: 0.5,
        neg_threshold: None,
        min_speech_ms: 0,
        min_silence_ms: 2000,
        speech_pad_ms: 400,
        max_speech_s: 30,
    };
    assert!(speech_chunks(&silent, 400 * 512, &rules).is_empty());
    assert!(collect_windows(&[]).is_empty());
}
