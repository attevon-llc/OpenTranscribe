//! Whisper's log-mel front end: the geometry both padding modes share, the filterbank and the DFT
//! basis (WN plan section 5.4, decisions WN-8 and D16).
//!
//! Whisper features are `log10` mel energies of a 400-sample periodic-Hann STFT with a 160-sample
//! hop over 16 kHz audio, clamped to `max - 8` and mapped by `(x + 4) / 4`, `[n_mels][3000]` per
//! 30 s window. Two engines disagree on where the padding goes (plan F13), so there are two modes:
//!
//! - [`PadMode::FeaturesZero`]: faster-whisper 1.2.1's batched pipeline, the v0.7.0 baseline.
//!   `FeatureExtractor.__call__` pads the chunk's waveform with 160 zero samples, centre-pads it by
//!   reflection, drops the last STFT frame and takes `max - 8` over the frames that remain; the
//!   pipeline then drops one more frame and pads the **features** with 0.0 to 3,000 frames
//!   (`feature_extractor.py:198-230`, `transcribe.py:463-516`, `audio.py:117-129`). The maximum
//!   therefore covers `len / 160 + 1` frames, one more than the `len / 160` frames kept.
//! - [`PadMode::AudioZero`]: `transformers`' `WhisperFeatureExtractor` and `openai/whisper`'s
//!   `log_mel_spectrogram`, which pad the **audio** with zeros to 30 s first; all 3,000 frames are
//!   computed and the maximum covers all of them.
//!
//! The device path ([`device`]) and the f64 host reference ([`crate::reference::mel`]) share this
//! geometry; the reference is checked against both engines on the CPU
//! (`tests/fixtures/mel/`, written by `scripts/wn_oracle/oracle_mel.py`).

pub mod bank;
pub mod device;

/// Sample rate of every Whisper model.
pub const SAMPLE_RATE: u32 = 16_000;
/// STFT length (25 ms).
pub const N_FFT: usize = 400;
/// STFT hop (10 ms).
pub const HOP: usize = 160;
/// One-sided frequency bins of the STFT.
pub const BINS: usize = N_FFT / 2 + 1;
/// Feature frames per window (30 s).
pub const FRAMES: usize = 3000;
/// Samples per window (30 s).
pub const WINDOW_SAMPLES: usize = FRAMES * HOP;
/// Frames computed per window: [`FRAMES`] plus the one faster-whisper's maximum still covers when
/// a chunk is exactly 30 s long.
pub const ROWS_PER_WINDOW: usize = FRAMES + 1;
/// The reflect pad on each side of the waveform (`stft(center=True)`).
const CENTER_PAD: usize = N_FFT / 2;
/// The zeros faster-whisper's extractor appends to a chunk (`padding=160`).
const TAIL_ZEROS: usize = 160;

/// Where a window's padding goes (plan F13).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum PadMode {
    /// faster-whisper's batched pipeline: log-mel on the chunk, features padded with 0.0.
    FeaturesZero,
    /// `transformers` and `openai/whisper`: audio padded with zeros to 30 s.
    AudioZero,
}

/// Why a front-end call was refused.
#[derive(Debug, thiserror::Error)]
pub enum MelError {
    /// A window is longer than 30 s; the window planner never makes one, and faster-whisper would
    /// take its maximum over frames this front end does not compute.
    #[error("a window of {samples} samples is longer than {WINDOW_SAMPLES} (30 s)")]
    WindowTooLong {
        /// Its length.
        samples: usize,
    },
    /// The mel bin count cannot be a Whisper filterbank.
    #[error("{n_mels} mel bins: Whisper uses 80, or 128 from large-v3 on")]
    MelBins {
        /// The count asked for.
        n_mels: usize,
    },
    /// A window reaches past the PCM it is cut from.
    #[error("window {index} ends at sample {end}, past the {available} samples of its PCM")]
    OutOfRange {
        /// The window's position in the list.
        index: usize,
        /// One past its last sample.
        end: u64,
        /// Samples the PCM holds.
        available: u64,
    },
    /// The driver, a load, a launch or the product failed.
    #[error(transparent)]
    Cuda(#[from] cudakit::Error),
    /// A driver call outside cudakit's wrappers failed.
    #[error(transparent)]
    Driver(#[from] cudakit::cudarc::driver::DriverError),
}

/// The frames of one window in a padding mode.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WindowFrames {
    /// Samples of the waveform the STFT reflects at its ends: the chunk plus faster-whisper's 160
    /// zeros, or 30 s.
    pub padded_len: usize,
    /// Frames the `max - 8` clamp is taken over.
    pub max_frames: usize,
    /// Frames of features kept; the rest of the 3,000 are 0.0 ([`PadMode::FeaturesZero`] only).
    pub out_frames: usize,
}

impl PadMode {
    /// The frames of a window of `samples` samples.
    ///
    /// # Errors
    ///
    /// [`MelError::WindowTooLong`] above 30 s.
    pub fn frames(self, samples: usize) -> Result<WindowFrames, MelError> {
        if samples > WINDOW_SAMPLES {
            return Err(MelError::WindowTooLong { samples });
        }
        Ok(match self {
            // stft over `samples + 160 + 2 · 200` gives `(samples + 160) / 160 + 1` frames; the
            // extractor drops the last, the pipeline one more.
            Self::FeaturesZero => WindowFrames {
                padded_len: samples + TAIL_ZEROS,
                max_frames: samples / HOP + 1,
                out_frames: samples / HOP,
            },
            // 3,001 frames over 30 s, the last dropped (`log_spec[:, :-1]`).
            Self::AudioZero => WindowFrames {
                padded_len: WINDOW_SAMPLES,
                max_frames: FRAMES,
                out_frames: FRAMES,
            },
        })
    }
}

/// The waveform index frame `frame` reads at tap `tap`, before reflection: the STFT is centred,
/// so tap 0 of frame 0 is 200 samples before the first.
#[must_use]
pub fn tap_index(frame: usize, tap: usize) -> i64 {
    (frame * HOP + tap) as i64 - CENTER_PAD as i64
}

/// numpy's `pad(mode="reflect")` index into a waveform of `len` samples, for a pad of any width:
/// numpy reflects again where one reflection is not enough, which is periodic reflection with
/// period `2 (len - 1)`. A one-sample waveform repeats its sample.
#[must_use]
pub fn reflect(index: i64, len: usize) -> usize {
    if len < 2 {
        return 0;
    }
    let period = 2 * (len as i64 - 1);
    let m = index.rem_euclid(period);
    if m < len as i64 {
        m as usize
    } else {
        (period - m) as usize
    }
}

/// Checks a mel bin count: positive, and below the 201 STFT bins.
///
/// # Errors
///
/// [`MelError::MelBins`] otherwise.
pub fn check_mel_bins(n_mels: usize) -> Result<(), MelError> {
    if n_mels == 0 || n_mels >= BINS {
        return Err(MelError::MelBins { n_mels });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn frame_counts_follow_the_dropped_last_frames() {
        // Exactly 30 s: 3,002 STFT frames, 3,001 in the maximum, 3,000 kept.
        assert_eq!(
            PadMode::FeaturesZero.frames(WINDOW_SAMPLES).unwrap(),
            WindowFrames {
                padded_len: WINDOW_SAMPLES + 160,
                max_frames: 3001,
                out_frames: 3000
            }
        );
        // Shorter than one hop: one frame in the maximum, none kept.
        let sub = PadMode::FeaturesZero.frames(100).unwrap();
        assert_eq!((sub.max_frames, sub.out_frames), (1, 0));
        let one = PadMode::FeaturesZero.frames(160).unwrap();
        assert_eq!((one.max_frames, one.out_frames), (2, 1));
        let odd = PadMode::FeaturesZero.frames(32_037).unwrap();
        assert_eq!((odd.max_frames, odd.out_frames), (201, 200));
        let audio = PadMode::AudioZero.frames(37).unwrap();
        assert_eq!(
            (audio.padded_len, audio.max_frames, audio.out_frames),
            (WINDOW_SAMPLES, 3000, 3000)
        );
        assert!(matches!(
            PadMode::AudioZero.frames(WINDOW_SAMPLES + 1),
            Err(MelError::WindowTooLong { .. })
        ));
    }

    #[test]
    fn reflection_matches_numpy_for_pads_wider_than_the_waveform() {
        // np.pad([0, 1, 2], 4, mode="reflect") and np.pad(np.arange(5), (9, 12), mode="reflect").
        let short: Vec<usize> = (-4..7).map(|i| reflect(i, 3)).collect();
        assert_eq!(short, [0, 1, 2, 1, 0, 1, 2, 1, 0, 1, 2]);
        let long: Vec<usize> = (-9..17).map(|i| reflect(i, 5)).collect();
        assert_eq!(
            long,
            [
                1, 0, 1, 2, 3, 4, 3, 2, 1, 0, 1, 2, 3, 4, 3, 2, 1, 0, 1, 2, 3, 4, 3, 2, 1, 0
            ]
        );
        assert_eq!(tap_index(0, 0), -200);
        assert_eq!(tap_index(2, 399), 519);
    }
}
