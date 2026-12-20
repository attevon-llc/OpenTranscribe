//! WAV reading for the example binaries and tests that take 16 kHz mono recordings.

use std::path::Path;

/// Reads a 16 kHz mono signed 16-bit WAV as `f32` samples in `[-1, 1)`.
///
/// # Errors
/// The file cannot be read, or is not 16 kHz mono s16.
pub fn read_mono_16k_wav(path: &Path) -> Result<Vec<f32>, Box<dyn std::error::Error>> {
    let mut reader = hound::WavReader::open(path)?;
    let spec = reader.spec();
    if spec.sample_rate != 16_000 || spec.channels != 1 || spec.bits_per_sample != 16 {
        return Err(format!("{}: expected 16 kHz mono s16, got {spec:?}", path.display()).into());
    }
    Ok(reader
        .samples::<i16>()
        .map(|s| s.map(|v| f32::from(v) / 32768.0))
        .collect::<Result<Vec<f32>, _>>()?)
}
