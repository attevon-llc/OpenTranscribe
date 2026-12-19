//! The envelope reproduces the v0.7.0 generator's stored waveforms.
//!
//! Golden files come from `generate_from_16khz_wav` on the committed fixtures
//! (a v0.7.0 build, since removed; the JSON here is the oracle).

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]

use std::path::Path;

use ot_engine_audio::waveform::{EnergyEnvelope, WAVEFORM_SAMPLE_RATE};
use serde_json::Value;

fn check(fixture: &str) {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let wav = root
        .join("../../../backend/tests/fixtures/media")
        .join(format!("{fixture}.wav"));
    let golden: Value = serde_json::from_str(
        &std::fs::read_to_string(
            root.join("tests/golden")
                .join(format!("{fixture}.waveform.json")),
        )
        .unwrap(),
    )
    .unwrap();
    let samples: Vec<i16> = hound::WavReader::open(wav)
        .unwrap()
        .samples::<i16>()
        .map(Result::unwrap)
        .collect();
    let mut envelope = EnergyEnvelope::new();
    for block in samples.chunks(16_000) {
        envelope.push(block);
    }
    for wave in envelope.finish().unwrap() {
        let expected = &golden[format!("waveform_{}", wave.resolution)];
        assert_eq!(expected["sample_rate"], WAVEFORM_SAMPLE_RATE);
        assert_eq!(expected["samples"], wave.resolution);
        assert!(
            (expected["duration"].as_f64().unwrap() - wave.duration_s).abs() < 1e-9,
            "duration"
        );
        let want: Vec<i64> = expected["data"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_i64().unwrap())
            .collect();
        assert_eq!(want.len(), wave.data.len());
        let differences: Vec<i64> = want
            .iter()
            .zip(&wave.data)
            .map(|(&w, &g)| (w - i64::from(g)).abs())
            .collect();
        let worst = differences.iter().copied().max().unwrap();
        let beyond_one = differences.iter().filter(|&&d| d > 1).count();
        // The generator resamples 16 kHz to 22 050 Hz with a polyphase filter before it takes
        // chunk RMS; the envelope reads the 16 kHz energy instead. Longer chunks agree to one
        // unit; at 2000 points a chunk is 5 ms (80 samples) and the filter's smearing across the
        // chunk edges shows: under 3% of points are more than one unit off, none more than four
        // (of 255). Exact agreement would need the same polyphase filter on the hot path.
        assert!(
            worst <= 4 && beyond_one * 20 <= wave.resolution,
            "{fixture} at {}: worst difference {worst}, {beyond_one} points beyond one unit",
            wave.resolution
        );
    }
}

#[test]
fn waveform_matches_python_sample_short() {
    check("sample_short");
}

#[test]
fn waveform_matches_python_fox_speech() {
    check("fox_speech");
}
