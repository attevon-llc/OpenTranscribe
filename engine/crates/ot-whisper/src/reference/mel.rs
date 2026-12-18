//! Host reference of the device log-mel (`wmel_*`), in f64.
//!
//! The definition, computed directly: samples `s16 / 32768` (faster-whisper's `decode_audio`),
//! the window's padding ([`PadMode`]), numpy's reflect padding, a direct DFT of each Hann-windowed
//! frame, `|X|²` of the 201 one-sided bins, the Slaney filterbank, `log10(max(·, 1e-10))`, the
//! `max - 8` clamp over the frames [`PadMode::frames`] names, `(x + 4) / 4`, and 0.0 for the
//! frames past the audio in [`PadMode::FeaturesZero`]. Every step is f64, so the reference sits
//! below the f32 engines it is checked against (`mel_tests.rs`: faster-whisper 1.2.1 and
//! `transformers` 5.10.4) and the device is judged against the reference, not an engine's rounding.
//!
//! Sources: faster-whisper 1.2.1 `feature_extractor.py` (`stft`, `__call__`) and `audio.py`
//! (`pad_or_trim`); `openai/whisper` `audio.py` (`log_mel_spectrogram`).

use crate::mel::bank::{hann, mel_filters, twiddles};
use crate::mel::{
    BINS, FRAMES, MelError, N_FFT, PadMode, WindowFrames, check_mel_bins, reflect, tap_index,
};

/// The power spectrum of a window: `[max_frames][201]`, f64.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct Power {
    /// The window's frames in its padding mode.
    pub frames: WindowFrames,
    /// `|X|²` per frame and bin.
    pub power: Vec<f64>,
}

/// The power spectrum of the frames the window's maximum covers.
///
/// # Errors
///
/// [`MelError::WindowTooLong`] above 30 s.
pub(crate) fn power(pcm: &[i16], mode: PadMode) -> Result<Power, MelError> {
    let frames = mode.frames(pcm.len())?;
    let sample = |j: usize| pcm.get(j).map_or(0.0, |s| f64::from(*s) / 32768.0);
    let window = hann();
    let (cos, sin) = twiddles();
    let mut power = Vec::with_capacity(frames.max_frames * BINS);
    let mut frame = vec![0.0; N_FFT];
    for t in 0..frames.max_frames {
        for (n, x) in frame.iter_mut().enumerate() {
            *x = window[n] * sample(reflect(tap_index(t, n), frames.padded_len));
        }
        power.extend((0..BINS).map(|k| {
            let (mut re, mut im) = (0.0, 0.0);
            for (n, x) in frame.iter().enumerate() {
                let m = (k * n) % N_FFT;
                re += x * cos[m];
                im -= x * sin[m];
            }
            re * re + im * im
        }));
    }
    Ok(Power { frames, power })
}

/// The `log10(max(mel, 1e-10))` energies of a window, `[n_mels][max_frames]`: what
/// `wmel_power_mel_log` computes.
///
/// # Errors
///
/// [`MelError::MelBins`] for a count that is not a filterbank.
pub(crate) fn log_energies(power: &Power, n_mels: usize) -> Result<Vec<f64>, MelError> {
    check_mel_bins(n_mels)?;
    let filters = mel_filters(n_mels)?;
    let max_frames = power.frames.max_frames;
    let mut log = vec![0.0; n_mels * max_frames];
    for (t, bins) in power.power.chunks_exact(BINS).enumerate() {
        for (m, filter) in filters.chunks_exact(BINS).enumerate() {
            let energy: f64 = filter.iter().zip(bins).map(|(w, p)| w * p).sum();
            log[m * max_frames + t] = energy.max(1e-10).log10();
        }
    }
    Ok(log)
}

/// Whisper features `[n_mels][3000]` from a window's power spectrum: the clamp at the maximum
/// over the `max_frames` frames minus 8, `(x + 4) / 4`, and 0.0 past `out_frames`.
///
/// # Errors
///
/// [`MelError::MelBins`] for a count that is not a filterbank.
pub(crate) fn features(power: &Power, n_mels: usize) -> Result<Vec<f64>, MelError> {
    let log = log_energies(power, n_mels)?;
    let WindowFrames {
        max_frames,
        out_frames,
        ..
    } = power.frames;
    let floor = log.iter().copied().fold(f64::NEG_INFINITY, f64::max) - 8.0;
    let mut out = vec![0.0; n_mels * FRAMES];
    for (row, values) in out
        .chunks_exact_mut(FRAMES)
        .zip(log.chunks_exact(max_frames))
    {
        for (o, v) in row.iter_mut().zip(&values[..out_frames]) {
            *o = (v.max(floor) + 4.0) / 4.0;
        }
    }
    Ok(out)
}

/// Whisper features `[n_mels][3000]` of one window of s16 PCM in `mode`.
///
/// # Errors
///
/// [`MelError`] for a window above 30 s or a mel bin count that is not a filterbank.
pub fn log_mel(pcm: &[i16], n_mels: usize, mode: PadMode) -> Result<Vec<f64>, MelError> {
    features(&power(pcm, mode)?, n_mels)
}

#[cfg(test)]
#[path = "mel_tests.rs"]
mod tests;
