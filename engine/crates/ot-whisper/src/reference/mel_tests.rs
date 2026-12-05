//! The log-mel reference against faster-whisper 1.2.1 and `transformers` 5.10.4 on the CPU
//! (`tests/fixtures/mel/`, written by `scripts/wn_oracle/oracle_mel.py`), and against an f32
//! emulation of the device's order of operations.

use std::collections::HashMap;
use std::path::{Path, PathBuf};

use serde::Deserialize;

use super::*;
use crate::mel::bank::{SparseMel, bin_power, dft_basis};
use crate::mel::{ROWS_PER_WINDOW, WINDOW_SAMPLES};

/// The plan's bound for the reference against faster-whisper's features (section 5.4).
const ENGINE_MAX_ABS: f64 = 1e-5;

#[derive(Debug, Deserialize)]
struct Fixture {
    faster_whisper: String,
    transformers: String,
    frames: usize,
    clips: Vec<Clip>,
    cases: Vec<Case>,
}

#[derive(Debug, Deserialize)]
struct Clip {
    name: String,
    samples: usize,
}

#[derive(Debug, Deserialize)]
struct Case {
    clip: String,
    mode: String,
    oracle: String,
    n_mels: usize,
    loudest: f64,
    frames: Vec<usize>,
    file: String,
}

fn dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/mel")
}

fn fixture() -> Fixture {
    serde_json::from_slice(&std::fs::read(dir().join("mel.json")).unwrap()).unwrap()
}

fn clips(fixture: &Fixture) -> HashMap<String, Vec<i16>> {
    fixture
        .clips
        .iter()
        .map(|clip| {
            let bytes = std::fs::read(dir().join(format!("clips/{}.s16", clip.name))).unwrap();
            let pcm: Vec<i16> = bytes
                .chunks_exact(2)
                .map(|b| i16::from_le_bytes([b[0], b[1]]))
                .collect();
            assert_eq!(pcm.len(), clip.samples, "{}", clip.name);
            (clip.name.clone(), pcm)
        })
        .collect()
}

fn mode_of(case: &Case) -> PadMode {
    match (case.mode.as_str(), case.oracle.as_str()) {
        ("features_zero", "faster_whisper") => PadMode::FeaturesZero,
        ("audio_zero", "transformers") => PadMode::AudioZero,
        other => panic!("unknown case {other:?}"),
    }
}

/// The oracle's features at the case's frames, `[n_mels][frames.len()]`.
fn oracle(case: &Case) -> Vec<f32> {
    std::fs::read(dir().join(&case.file))
        .unwrap()
        .chunks_exact(4)
        .map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]]))
        .collect()
}

/// Max-abs of `features` against the oracle over the case's stored frames.
fn max_abs(case: &Case, features: &[f64]) -> f64 {
    let expected = oracle(case);
    assert_eq!(expected.len(), case.n_mels * case.frames.len());
    let mut worst = 0.0f64;
    for m in 0..case.n_mels {
        for (i, t) in case.frames.iter().enumerate() {
            let e = f64::from(expected[m * case.frames.len() + i]);
            worst = worst.max((features[m * FRAMES + t] - e).abs());
        }
    }
    worst
}

#[test]
fn the_reference_matches_faster_whisper_and_transformers() {
    let fixture = fixture();
    assert_eq!(
        (
            fixture.faster_whisper.as_str(),
            fixture.transformers.as_str()
        ),
        ("1.2.1", "5.10.4")
    );
    assert_eq!(fixture.frames, FRAMES);
    assert_eq!(fixture.cases.len(), fixture.clips.len() * 4);
    let clips = clips(&fixture);
    let mut powers: HashMap<(String, PadMode), Power> = HashMap::new();
    let mut failures = Vec::new();
    for case in &fixture.cases {
        let mode = mode_of(case);
        let power = powers
            .entry((case.clip.clone(), mode))
            .or_insert_with(|| power(&clips[&case.clip], mode).unwrap());
        let features = features(power, case.n_mels).unwrap();
        let worst = max_abs(case, &features);
        eprintln!(
            "{:<15} {:<13} {:>3} mels  max-abs {worst:.2e}",
            case.clip, case.mode, case.n_mels
        );
        if worst > ENGINE_MAX_ABS {
            failures.push(format!(
                "{} {} {}: {worst:e}",
                case.clip, case.mode, case.n_mels
            ));
        }
        if mode == PadMode::FeaturesZero {
            // The features past the audio are exactly 0.0, as `pad_or_trim` writes them.
            let kept = power.frames.out_frames;
            assert!(
                features
                    .chunks_exact(FRAMES)
                    .all(|row| row[kept..].iter().all(|v| *v == 0.0))
            );
        }
    }
    assert!(
        failures.is_empty(),
        "outside {ENGINE_MAX_ABS:e}: {failures:#?}"
    );
}

#[test]
fn a_quiet_window_keeps_its_own_maximum() {
    // The F13 trap: a maximum that sees the zero-filled padding is lifted to log10 = 0, which
    // clamps the quiet window's silence at -8 instead of its own maximum - 8.
    let fixture = fixture();
    let quiet: Vec<&Case> = fixture
        .cases
        .iter()
        .filter(|c| c.clip == "quiet_chirp_2s")
        .collect();
    assert!(
        quiet.iter().all(|c| c.loudest < 1.0),
        "the clip is not quiet"
    );
    let pcm = &clips(&fixture)["quiet_chirp_2s"];
    for case in quiet {
        let features = log_mel(pcm, case.n_mels, mode_of(case)).unwrap();
        let loudest = features.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        assert!((loudest - case.loudest).abs() < ENGINE_MAX_ABS);
        let floor = features
            .chunks_exact(FRAMES)
            .flat_map(|row| &row[..200])
            .copied()
            .fold(f64::INFINITY, f64::min);
        // Digital silence is log10(1e-10) = -10, above this window's max - 8, so it stays -10:
        // (-10 + 4) / 4 = -1.5. A maximum lifted to 0 would clamp it to (-8 + 4) / 4 = -1.
        assert!(case.loudest - 2.0 < -1.5);
        assert!(
            (floor + 1.5).abs() < ENGINE_MAX_ABS,
            "{} {}: floor {floor}, loudest {}",
            case.mode,
            case.n_mels,
            case.loudest
        );
    }
}

#[test]
fn windows_past_thirty_seconds_and_bad_mel_counts_are_refused() {
    let long = vec![0i16; WINDOW_SAMPLES + 1];
    assert!(matches!(
        log_mel(&long, 80, PadMode::FeaturesZero),
        Err(MelError::WindowTooLong { .. })
    ));
    assert!(matches!(
        log_mel(&[0; 10], 0, PadMode::AudioZero),
        Err(MelError::MelBins { n_mels: 0 })
    ));
    // An empty window is all padding: no frame is kept, the features are 0.0.
    let empty = log_mel(&[], 80, PadMode::FeaturesZero).unwrap();
    assert!(empty.iter().all(|v| *v == 0.0));
}

/// The device's order of operations in f32 on the host: frames of raw samples times the rounded
/// windowed basis (a sequential FP32 dot product standing in for the FP32 GEMM), `re² + im²`, the
/// sparse f32 filters, `log10`, the clamp. `[n_mels][3000]`.
fn device_order(pcm: &[i16], n_mels: usize, mode: PadMode) -> Vec<f64> {
    let frames = mode.frames(pcm.len()).unwrap();
    let basis = dft_basis();
    let sparse = SparseMel::new(n_mels).unwrap();
    let sample = |j: usize| pcm.get(j).map_or(0.0, |s| f32::from(*s) / 32768.0);
    let mut log = vec![0.0f32; n_mels * frames.max_frames];
    for t in 0..frames.max_frames {
        let frame: Vec<f32> = (0..N_FFT)
            .map(|n| sample(reflect(tap_index(t, n), frames.padded_len)))
            .collect();
        let row: Vec<f32> = basis
            .chunks_exact(N_FFT)
            .map(|b| {
                b.iter()
                    .zip(&frame)
                    .fold(0.0f32, |a, (x, y)| x.mul_add(*y, a))
            })
            .collect();
        for m in 0..n_mels {
            let (first, count, offset) = (
                sparse.first[m] as usize,
                sparse.count[m] as usize,
                sparse.offset[m] as usize,
            );
            let energy = (0..count).fold(0.0f32, |a, i| {
                sparse.weights[offset + i].mul_add(bin_power(&row, first + i), a)
            });
            log[m * frames.max_frames + t] = energy.max(1e-10).log10();
        }
    }
    let floor = log.iter().copied().fold(f32::NEG_INFINITY, f32::max) - 8.0;
    let mut out = vec![0.0; n_mels * FRAMES];
    for (row, values) in out
        .chunks_exact_mut(FRAMES)
        .zip(log.chunks_exact(frames.max_frames))
    {
        for (o, v) in row.iter_mut().zip(&values[..frames.out_frames]) {
            *o = f64::from((v.max(floor) + 4.0) / 4.0);
        }
    }
    out
}

#[test]
fn the_device_order_in_f32_stays_inside_the_front_end_class() {
    // The GEMM DFT's accuracy before any GPU runs (plan section 2.4: the in-kernel FFT is the
    // fallback if it misses the class). The class is max-abs 1e-3 in the normalised domain,
    // against this f64 reference; FP16 storage adds up to half an FP16 ulp on top.
    assert_eq!(ROWS_PER_WINDOW, FRAMES + 1);
    let fixture = fixture();
    let clips = clips(&fixture);
    for name in ["tones_1s", "quiet_chirp_2s", "gaps_7s", "tiny"] {
        for (n_mels, mode) in [(128, PadMode::FeaturesZero), (80, PadMode::AudioZero)] {
            let pcm = &clips[name];
            let reference = log_mel(pcm, n_mels, mode).unwrap();
            let device = device_order(pcm, n_mels, mode);
            let worst = reference
                .iter()
                .zip(&device)
                .map(|(r, d)| (r - d).abs())
                .fold(0.0, f64::max);
            eprintln!("{name:<15} {mode:?} {n_mels}: f32 device order max-abs {worst:.2e}");
            assert!(worst < 1e-4, "{name} {mode:?} {n_mels}: {worst:e}");
        }
    }
}
