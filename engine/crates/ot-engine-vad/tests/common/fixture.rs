//! The recorded faster-whisper fixture (scripts/engine_fixtures/record_silero_probs.py).

use ot_engine_vad::RegionParams;
use serde::Deserialize;

const FIXTURE: &str = include_str!("../fixtures/silero_v6_sample_short.json");

#[derive(Deserialize)]
pub(crate) struct Fixture {
    pub audio_samples: u64,
    pub probs: Vec<f32>,
    pub cases: Vec<Case>,
}

#[derive(Deserialize)]
pub(crate) struct Case {
    pub params: Params,
    pub regions: Vec<[u64; 2]>,
}

#[derive(Deserialize)]
pub(crate) struct Params {
    pub threshold: f32,
    pub neg_threshold: Option<f32>,
    pub min_speech_ms: u32,
    pub min_silence_ms: u32,
    pub speech_pad_ms: u32,
}

impl Params {
    pub(crate) fn region_params(&self) -> RegionParams {
        RegionParams {
            threshold: self.threshold,
            neg_threshold: self.neg_threshold,
            min_speech_ms: self.min_speech_ms,
            min_silence_ms: self.min_silence_ms,
            speech_pad_ms: self.speech_pad_ms,
        }
    }
}

pub(crate) fn fixture() -> Result<Fixture, serde_json::Error> {
    serde_json::from_str(FIXTURE)
}
