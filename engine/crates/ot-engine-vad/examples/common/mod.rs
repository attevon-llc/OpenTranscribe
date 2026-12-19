//! What the VAD examples share: the app's region options, a finished recording held in memory and
//! a 16 kHz mono WAV reader.

use std::error::Error;
use std::ops::Range;
use std::path::Path;

use ot_engine_audio::spool::{PcmError, PcmRead, check_range};
use ot_engine_vad::RegionParams;

/// The app's VAD options (`DEFAULT_VAD_*` of `backend/app/core/constants/transcription.py`).
pub(crate) const PARAMS: RegionParams = RegionParams {
    threshold: 0.5,
    neg_threshold: None,
    min_speech_ms: 250,
    min_silence_ms: 2000,
    speech_pad_ms: 400,
};

/// A finished recording held in memory.
pub(crate) struct Whole(pub(crate) Vec<f32>);

impl PcmRead for Whole {
    fn watermark(&self) -> u64 {
        self.0.len() as u64
    }

    fn is_complete(&self) -> bool {
        true
    }

    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        check_range(&range, out.len(), self.watermark())?;
        let start = usize::try_from(range.start).unwrap_or(usize::MAX);
        out.copy_from_slice(&self.0[start..start + out.len()]);
        Ok(())
    }

    fn read_s16(&self, _range: Range<u64>, _out: &mut [i16]) -> Result<(), PcmError> {
        Err(PcmError::Io(std::io::Error::other("not used by the scan")))
    }
}

pub(crate) fn read_wav(path: &Path) -> Result<Vec<f32>, Box<dyn Error>> {
    let mut reader = hound::WavReader::open(path)?;
    let spec = reader.spec();
    if (spec.sample_rate, spec.channels, spec.bits_per_sample) != (16_000, 1, 16) {
        return Err(format!("{}: need 16 kHz mono 16-bit PCM", path.display()).into());
    }
    Ok(reader
        .samples::<i16>()
        .map(|s| s.map(|x| f32::from(x) / 32768.0))
        .collect::<Result<_, _>>()?)
}
