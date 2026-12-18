//! `regions()` equals faster-whisper 1.2.1's `get_speech_timestamps` on its own recorded
//! probabilities (fixture written by scripts/engine/fixtures/record_silero_probs.py).

#[path = "common/fixture.rs"]
mod fixture;

use ot_engine_vad::regions::pad_regions;
use ot_engine_vad::{VadFrames, regions};

#[test]
fn vad_regions_from_recorded_probabilities() -> Result<(), serde_json::Error> {
    let fx = fixture::fixture()?;
    assert!(
        fx.cases.len() >= 2,
        "the fixture must hold several parameter sets"
    );
    let frames = VadFrames::from_parts(fx.probs, fx.audio_samples, true);
    for case in &fx.cases {
        let got: Vec<[u64; 2]> = regions(&frames, &case.params.region_params())
            .into_iter()
            .map(|r| [r.start, r.end])
            .collect();
        assert_eq!(got, case.regions, "threshold {}", case.params.threshold);
    }
    Ok(())
}

#[test]
fn no_speech_gives_no_regions_and_open_speech_ends_at_the_audio() {
    let silent = VadFrames::from_parts(vec![0.1; 40], 40 * 512, true);
    assert!(regions(&silent, &ot_engine_vad::RegionParams::default()).is_empty());

    let tail = VadFrames::from_parts(vec![0.1, 0.1, 0.9, 0.9], 4 * 512 - 100, true);
    let params = ot_engine_vad::RegionParams {
        speech_pad_ms: 0,
        ..ot_engine_vad::RegionParams::default()
    };
    let open_to_the_end = 1024..4 * 512 - 100;
    assert_eq!(regions(&tail, &params), Vec::from([open_to_the_end]));
}

/// Silero halves a gap with Python's `//`, which rounds down: `-3 // 2` is `-2`, so regions that
/// overlap by three samples each give up two and end one sample apart. Rounding towards zero
/// (`-1`) would leave them overlapping by one sample, the same audio decoded twice.
#[test]
fn an_odd_overlap_is_halved_downwards_like_pythons_floor_division() {
    let mut speeches = [(100, 210), (207, 300)];
    pad_regions(&mut speeches, 50, 1000);
    assert_eq!(speeches, [(50, 208), (209, 350)]);

    let mut even = [(100, 210), (206, 300)];
    pad_regions(&mut even, 50, 1000);
    assert_eq!(even, [(50, 208), (208, 350)]);

    let mut odd_gap = [(100, 200), (203, 300)];
    pad_regions(&mut odd_gap, 50, 1000);
    assert_eq!(odd_gap, [(50, 201), (202, 350)]);
}
