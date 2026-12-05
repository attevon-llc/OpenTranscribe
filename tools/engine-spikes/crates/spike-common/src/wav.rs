//! WAV input. Spikes read the corpus WAVs, which are already 16 kHz mono; anything else is
//! rejected rather than resampled, because a resampler here would change what is measured.

use std::io::Read;
use std::path::Path;

use crate::error::{Result, SpikeError};

/// Required sample rate of every spike input.
pub const SAMPLE_RATE: u32 = 16_000;

/// Read a WAV file as mono 16 kHz `f32` samples in `[-1, 1]`.
///
/// # Errors
///
/// Returns [`SpikeError::Wav`] when the file is unreadable or is not 16 kHz mono PCM16/PCM32/f32.
pub fn read_mono_16k(path: &Path) -> Result<Vec<f32>> {
    let file = std::fs::File::open(path).map_err(|source| SpikeError::Io {
        op: "read",
        path: path.to_path_buf(),
        source,
    })?;
    read_mono_16k_from(std::io::BufReader::new(file), &path.display().to_string())
}

/// [`read_mono_16k`] over any reader; `context` names the source in errors.
///
/// # Errors
///
/// Same as [`read_mono_16k`].
pub fn read_mono_16k_from(reader: impl Read, context: &str) -> Result<Vec<f32>> {
    let wav_error = |reason: String| SpikeError::Wav {
        context: context.to_owned(),
        reason,
    };
    let mut wav = hound::WavReader::new(reader).map_err(|e| wav_error(e.to_string()))?;
    let spec = wav.spec();
    if spec.channels != 1 || spec.sample_rate != SAMPLE_RATE {
        return Err(wav_error(format!(
            "expected 16 kHz mono, got {} Hz and {} channels",
            spec.sample_rate, spec.channels
        )));
    }
    match (spec.sample_format, spec.bits_per_sample) {
        (hound::SampleFormat::Int, 16) => wav
            .samples::<i16>()
            .map(|s| {
                s.map(|v| f32::from(v) / 32_768.0)
                    .map_err(|e| wav_error(e.to_string()))
            })
            .collect(),
        (hound::SampleFormat::Float, 32) => wav
            .samples::<f32>()
            .map(|s| s.map_err(|e| wav_error(e.to_string())))
            .collect(),
        (format, bits) => Err(wav_error(format!(
            "unsupported sample format {format:?}/{bits} bit"
        ))),
    }
}

/// The `[start_s, end_s)` slice of 16 kHz samples, clamped to the audio.
#[must_use]
pub fn slice_seconds(audio: &[f32], start_s: f64, end_s: f64) -> &[f32] {
    let to_index =
        |seconds: f64| ((seconds.max(0.0) * f64::from(SAMPLE_RATE)) as usize).min(audio.len());
    let (start, end) = (to_index(start_s), to_index(end_s));
    &audio[start..end.max(start)]
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn slices_by_seconds_and_clamps_to_the_audio() {
        let audio: Vec<f32> = (0..32_000).map(|i| i as f32).collect();
        assert_eq!(slice_seconds(&audio, 0.5, 0.5001).len(), 1);
        assert_eq!(slice_seconds(&audio, 1.0, 5.0).len(), 16_000);
        assert!(slice_seconds(&audio, 3.0, 4.0).is_empty());
        assert!(slice_seconds(&audio, 1.5, 1.0).is_empty());
    }

    fn wav_bytes(rate: u32, channels: u16, samples: &[i16]) -> Vec<u8> {
        let spec = hound::WavSpec {
            channels,
            sample_rate: rate,
            bits_per_sample: 16,
            sample_format: hound::SampleFormat::Int,
        };
        let mut cursor = Cursor::new(Vec::new());
        let mut writer = hound::WavWriter::new(&mut cursor, spec).unwrap();
        for sample in samples {
            writer.write_sample(*sample).unwrap();
        }
        writer.finalize().unwrap();
        cursor.into_inner()
    }

    #[test]
    fn scales_pcm16_to_unit_range() {
        let bytes = wav_bytes(16_000, 1, &[0, 16_384, -32_768]);
        let samples = read_mono_16k_from(Cursor::new(bytes), "t").unwrap();
        assert_eq!(samples, vec![0.0, 0.5, -1.0]);
    }

    #[test]
    fn rejects_other_rates_and_stereo() {
        assert!(read_mono_16k_from(Cursor::new(wav_bytes(44_100, 1, &[0])), "t").is_err());
        assert!(read_mono_16k_from(Cursor::new(wav_bytes(16_000, 2, &[0, 0])), "t").is_err());
    }
}
