//! Measures whether a recording could be scanned as independent segments, each started `W`
//! frames early from a reset state (the "segment-parallel Silero" idea): the stitched
//! probabilities against the sequential scan's, per warm-up length.
//!
//! ```text
//! OT_ENGINE_TEST_MODELS=<dir holding silero_vad_v6.onnx> \
//!   cargo run --release -p ot-engine-vad --example vad_segments -- <16 kHz mono wav>...
//! ```

use std::error::Error;
use std::path::{Path, PathBuf};

use ot_engine_vad::silero::{SILERO_V6_FILE, SileroV6};
use ot_engine_vad::{RegionParams, VadFrames, VadModel, regions};

const FRAME: usize = 512;
const SEGMENT: usize = 2048;
const PARAMS: RegionParams = RegionParams {
    threshold: 0.5,
    neg_threshold: None,
    min_speech_ms: 250,
    min_silence_ms: 2000,
    speech_pad_ms: 400,
};

fn read_wav(path: &Path) -> Result<Vec<f32>, Box<dyn Error>> {
    let mut reader = hound::WavReader::open(path)?;
    Ok(reader
        .samples::<i16>()
        .map(|s| s.map(|x| f32::from(x) / 32768.0))
        .collect::<Result<_, _>>()?)
}

fn main() -> Result<(), Box<dyn Error>> {
    let model = PathBuf::from(
        std::env::var_os("OT_ENGINE_TEST_MODELS").ok_or("OT_ENGINE_TEST_MODELS is not set")?,
    )
    .join(SILERO_V6_FILE);
    let mut silero = SileroV6::load(&model)?;
    for file in std::env::args().skip(1) {
        let mut audio = read_wav(Path::new(&file))?;
        let samples = audio.len() as u64;
        audio.resize(audio.len().div_ceil(FRAME) * FRAME, 0.0);
        let frames = audio.len() / FRAME;
        silero.reset();
        let reference = silero.push(&audio)?.to_vec();
        let want = regions(
            &VadFrames::from_parts(reference.clone(), samples, true),
            &PARAMS,
        );
        println!("{file}: {frames} frames, segments of {SEGMENT}");
        for warm in [0usize, 8, 16, 32, 64, 128, 256, 512] {
            let mut stitched = reference[..SEGMENT.min(frames)].to_vec();
            let mut start = SEGMENT;
            while start < frames {
                let end = (start + SEGMENT).min(frames);
                let from = start.saturating_sub(warm);
                silero.reset();
                let probs = silero.push(&audio[from * FRAME..end * FRAME])?;
                stitched.extend_from_slice(&probs[start - from..]);
                start = end;
            }
            let max = stitched
                .iter()
                .zip(&reference)
                .map(|(a, b)| (a - b).abs())
                .fold(0.0f32, f32::max);
            let flips = stitched
                .iter()
                .zip(&reference)
                .filter(|(a, b)| (**a >= 0.5) != (**b >= 0.5))
                .count();
            let over = stitched
                .iter()
                .zip(&reference)
                .filter(|(a, b)| (*a - *b).abs() > 1e-4)
                .count();
            let got = regions(&VadFrames::from_parts(stitched, samples, true), &PARAMS);
            println!(
                "  warm-up {warm:>4} frames: max |dp| {max:.2e}, frames over 1e-4 {over:>6}, \
                 0.5 flips {flips:>4}, regions equal {}",
                got == want
            );
        }
    }
    Ok(())
}
