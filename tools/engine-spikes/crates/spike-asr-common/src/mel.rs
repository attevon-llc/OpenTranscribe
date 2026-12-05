//! Whisper log-mel front end, a port of faster-whisper 1.2.1 `feature_extractor.py`
//! (`FeatureExtractor.get_mel_filters`, `stft`, `__call__`).
//!
//! Used by the S3 bin to feed `ct2rs_sys::Whisper::encode` the same features faster-whisper
//! would, and by S12 as the CPU-seconds-per-audio-hour proxy for CT2's front end. It runs on the
//! whole waveform: the log-spectrogram maximum that bounds the dynamic range is a whole-input
//! statistic in faster-whisper, so features per 30 s chunk are cut from this one result.

use realfft::RealFftPlanner;

/// Sampling rate Whisper expects.
pub const SAMPLE_RATE: usize = 16_000;
/// STFT size.
pub const N_FFT: usize = 400;
/// Hop length (10 ms).
pub const HOP: usize = 160;
/// Mel frames in one 30 s window.
pub const FRAMES_PER_WINDOW: usize = 3000;

/// Slaney-style mel filter bank, `n_mels x (n_fft / 2 + 1)`, row-major.
#[must_use]
pub fn mel_filters(sample_rate: usize, n_fft: usize, n_mels: usize) -> Vec<f32> {
    let bins = n_fft / 2 + 1;
    let fft_freqs: Vec<f64> = (0..bins)
        .map(|i| i as f64 * sample_rate as f64 / n_fft as f64)
        .collect();
    let (min_mel, max_mel) = (0.0, 45.245_640_471_924_965);
    let f_sp = 200.0 / 3.0;
    let min_log_hz = 1000.0;
    let min_log_mel = min_log_hz / f_sp;
    let logstep = 6.4f64.ln() / 27.0;
    let freqs: Vec<f64> = (0..n_mels + 2)
        .map(|i| {
            let mel = min_mel + (max_mel - min_mel) * i as f64 / (n_mels + 1) as f64;
            if mel >= min_log_mel {
                min_log_hz * (logstep * (mel - min_log_mel)).exp()
            } else {
                f_sp * mel
            }
        })
        .collect();
    let mut weights = vec![0f32; n_mels * bins];
    for m in 0..n_mels {
        let (lo, mid, hi) = (freqs[m], freqs[m + 1], freqs[m + 2]);
        let enorm = 2.0 / (hi - lo);
        for (k, f) in fft_freqs.iter().enumerate() {
            let lower = (f - lo) / (mid - lo);
            let upper = (hi - f) / (hi - mid);
            weights[m * bins + k] = (lower.min(upper).max(0.0) * enorm) as f32;
        }
    }
    weights
}

/// A log-mel spectrogram, `n_mels x frames`, row-major.
#[derive(Debug, Clone, PartialEq)]
pub struct LogMel {
    /// Mel bands.
    pub n_mels: usize,
    /// Time frames.
    pub frames: usize,
    /// `n_mels * frames` values.
    pub data: Vec<f32>,
}

fn reflect_pad(wave: &[f32], pad: usize) -> Vec<f32> {
    let n = wave.len();
    let mut out = Vec::with_capacity(n + 2 * pad);
    out.extend((1..=pad).rev().map(|i| wave[i.min(n - 1)]));
    out.extend_from_slice(wave);
    out.extend((1..=pad).map(|i| wave[n.saturating_sub(1 + i)]));
    out
}

/// faster-whisper's `FeatureExtractor.__call__`: 160 zero samples of padding, centred reflect
/// STFT with a periodic Hann window, power spectrum without its last frame, mel projection,
/// `log10` with a 1e-10 floor, a dynamic range of 8, then `(x + 4) / 4`.
///
/// Returns `None` for a waveform shorter than two samples (reflect padding needs one).
#[must_use]
pub fn log_mel(waveform: &[f32], n_mels: usize) -> Option<LogMel> {
    if waveform.len() < 2 {
        return None;
    }
    let mut padded = waveform.to_vec();
    padded.extend(std::iter::repeat_n(0.0, HOP));
    let centred = reflect_pad(&padded, N_FFT / 2);
    let window: Vec<f32> = (0..N_FFT)
        .map(|n| 0.5 - 0.5 * (2.0 * std::f64::consts::PI * n as f64 / N_FFT as f64).cos() as f32)
        .collect();
    let n_frames = 1 + (centred.len() - N_FFT) / HOP;
    let frames = n_frames - 1;
    let bins = N_FFT / 2 + 1;
    let fft = RealFftPlanner::<f32>::new().plan_fft_forward(N_FFT);
    let mut input = fft.make_input_vec();
    let mut spectrum = fft.make_output_vec();
    let mut scratch = fft.make_scratch_vec();
    let mut power = vec![0f32; bins * frames];
    for t in 0..frames {
        for (n, slot) in input.iter_mut().enumerate() {
            *slot = centred[t * HOP + n] * window[n];
        }
        if fft
            .process_with_scratch(&mut input, &mut spectrum, &mut scratch)
            .is_err()
        {
            return None;
        }
        for (k, c) in spectrum.iter().enumerate() {
            power[k * frames + t] = c.re * c.re + c.im * c.im;
        }
    }
    let filters = mel_filters(SAMPLE_RATE, N_FFT, n_mels);
    let mut data = vec![0f32; n_mels * frames];
    for m in 0..n_mels {
        let row = &filters[m * bins..(m + 1) * bins];
        for t in 0..frames {
            let mut acc = 0f32;
            for (k, w) in row.iter().enumerate() {
                acc += w * power[k * frames + t];
            }
            data[m * frames + t] = acc.max(1e-10).log10();
        }
    }
    let max = data.iter().copied().fold(f32::MIN, f32::max);
    for v in &mut data {
        *v = (v.max(max - 8.0) + 4.0) / 4.0;
    }
    Some(LogMel {
        n_mels,
        frames,
        data,
    })
}

impl LogMel {
    /// One window of `FRAMES_PER_WINDOW` frames starting at `start`, zero-padded past the end
    /// (faster-whisper's `pad_or_trim`), returned as `n_mels x FRAMES_PER_WINDOW` row-major.
    #[must_use]
    pub fn window(&self, start: usize) -> Vec<f32> {
        let mut out = vec![0f32; self.n_mels * FRAMES_PER_WINDOW];
        let take = self.frames.saturating_sub(start).min(FRAMES_PER_WINDOW);
        for m in 0..self.n_mels {
            let src = &self.data[m * self.frames + start..m * self.frames + start + take];
            out[m * FRAMES_PER_WINDOW..m * FRAMES_PER_WINDOW + take].copy_from_slice(src);
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tone(hz: f64, seconds: f64) -> Vec<f32> {
        (0..(seconds * SAMPLE_RATE as f64) as usize)
            .map(|i| (2.0 * std::f64::consts::PI * hz * i as f64 / SAMPLE_RATE as f64).sin() as f32)
            .collect()
    }

    #[test]
    fn filter_bank_has_the_slaney_shape() {
        let filters = mel_filters(SAMPLE_RATE, N_FFT, 80);
        assert_eq!(filters.len(), 80 * 201);
        let row = |m: usize| &filters[m * 201..(m + 1) * 201];
        assert!(row(0).iter().any(|w| *w > 0.0));
        // slaney scaling gives each band the same area under its triangle on the Hz axis, so the
        // wider high bands carry smaller peak weights than the narrow low ones
        let peak = |m: usize| row(m).iter().copied().fold(0.0, f32::max);
        assert!(peak(0) > peak(79));
    }

    #[test]
    fn frame_count_follows_padding_and_dropped_last_frame() {
        let mel = log_mel(&tone(440.0, 1.0), 80).unwrap();
        assert_eq!(mel.n_mels, 80);
        assert_eq!(mel.frames, (16_000 + HOP) / HOP);
        assert_eq!(mel.data.len(), 80 * mel.frames);
    }

    #[test]
    fn silence_is_a_constant_at_the_floor() {
        let mel = log_mel(&vec![0.0; 16_000], 80).unwrap();
        assert!(mel.data.iter().all(|v| (*v - (-1.5)).abs() < 1e-6));
    }

    #[test]
    fn a_tone_peaks_in_the_band_that_contains_it() {
        let mel = log_mel(&tone(1000.0, 1.0), 80).unwrap();
        let mid = mel.frames / 2;
        let best = (0..80)
            .max_by(|a, b| {
                mel.data[a * mel.frames + mid].total_cmp(&mel.data[b * mel.frames + mid])
            })
            .unwrap();
        let filters = mel_filters(SAMPLE_RATE, N_FFT, 80);
        let bin = 1000 * N_FFT / SAMPLE_RATE; // 25
        assert!(
            filters[best * 201 + bin] > 0.0,
            "band {best} does not cover 1 kHz"
        );
    }

    #[test]
    fn window_zero_pads_past_the_end_and_clips_the_dynamic_range() {
        let mel = log_mel(&tone(1000.0, 1.0), 80).unwrap();
        let w = mel.window(0);
        assert_eq!(w.len(), 80 * FRAMES_PER_WINDOW);
        assert_eq!(w[mel.frames], 0.0);
        let floor = mel.data.iter().copied().fold(f32::MIN, f32::max) - 2.0;
        assert!(
            mel.data.iter().all(|v| *v >= floor - 1e-6),
            "range of 8 in log10 is 2 after scaling"
        );
    }

    #[test]
    fn too_short_input_is_refused() {
        assert!(log_mel(&[0.1], 80).is_none());
    }
}
