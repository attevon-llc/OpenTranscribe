//! The log-mel front end: the constants the device kernels use and a CPU reference
//!
//! The reference follows faster-whisper 1.2.1 `FeatureExtractor.__call__` exactly as the
//! batched pipeline calls it on one VAD window (`transcribe.py`:
//! `feature_extractor(chunk)[..., :-1]`, then `pad_or_trim` to 3000 frames):
//!
//! 1. append 160 zero samples (`padding=160`);
//! 2. STFT with a periodic Hann window of 400, hop 160, centre reflect padding;
//! 3. power of every frame but the last, Slaney mel filters, `log10(max(x, 1e-10))`;
//! 4. clamp at `max - 8` over the whole window, then `(x + 4) / 4`;
//! 5. drop the last frame again and zero-pad (or cut) to 3000 frames.
//!
//! The device path computes step 2 as an FP32 GEMM against [`dft_basis`] (cudakit ships no
//! cuFFT; survey §5 row 3), step 3's filters as a second GEMM against [`mel_filters`], and
//! the rest in the `logmel_*` kernels. A window shorter than 30 s is therefore NOT the same
//! input as `transformers`' (which pads the audio to 30 s before the STFT): parity against
//! `transformers` feeds it these features (`py/hf_reference.py --features`).

use std::f64::consts::PI;

use crate::config::MEL_FRAMES;

/// Sample rate of every Whisper model
pub const SAMPLE_RATE: usize = 16_000;
/// STFT size
pub const N_FFT: usize = 400;
/// STFT hop
pub const HOP: usize = 160;
/// One-sided frequency bins, `N_FFT / 2 + 1`
pub const N_FREQ: usize = N_FFT / 2 + 1;
/// Zero samples appended before the STFT (`padding=160`)
pub const TAIL_PAD: usize = 160;
/// Samples of a 30 s window
pub const WINDOW_SAMPLES: usize = 30 * SAMPLE_RATE;

/// `np.hanning(401)[:-1]`, the periodic Hann window
pub fn hann() -> Vec<f64> {
    (0..N_FFT)
        .map(|n| 0.5 - 0.5 * (2.0 * PI * n as f64 / N_FFT as f64).cos())
        .collect()
}

/// The real DFT as a `[2 * N_FREQ, N_FFT]` matrix with the Hann window folded in: row `k`
/// is `w[n] cos(2 pi k n / N)`, row `N_FREQ + k` is `-w[n] sin(2 pi k n / N)`, so one GEMM of
/// raw frames against it gives the real and imaginary parts
pub fn dft_basis() -> Vec<f32> {
    let w = hann();
    let mut b = vec![0f32; 2 * N_FREQ * N_FFT];
    for k in 0..N_FREQ {
        for (n, wn) in w.iter().enumerate() {
            // (k n) mod N keeps the argument small, so the table is exact to f64 rounding
            let a = 2.0 * PI * ((k * n) % N_FFT) as f64 / N_FFT as f64;
            b[k * N_FFT + n] = (wn * a.cos()) as f32;
            b[(N_FREQ + k) * N_FFT + n] = (-wn * a.sin()) as f32;
        }
    }
    b
}

/// faster-whisper's `get_mel_filters(16000, 400, n_mels)` (Slaney scale and norm, the same
/// as librosa's default), as `[n_mels, N_FREQ]` f32
pub fn mel_filters(n_mels: usize) -> Vec<f32> {
    let fftfreqs: Vec<f64> = (0..N_FREQ)
        .map(|i| i as f64 * SAMPLE_RATE as f64 / N_FFT as f64)
        .collect();
    let (min_mel, max_mel) = (0.0, 45.245_640_471_924_965);
    let f_sp = 200.0 / 3.0;
    let min_log_hz = 1000.0;
    let min_log_mel = min_log_hz / f_sp;
    let logstep = 6.4f64.ln() / 27.0;
    let freqs: Vec<f64> = (0..n_mels + 2)
        .map(|i| {
            let m = min_mel + (max_mel - min_mel) * i as f64 / (n_mels + 1) as f64;
            if m >= min_log_mel {
                min_log_hz * (logstep * (m - min_log_mel)).exp()
            } else {
                f_sp * m
            }
        })
        .collect();
    let mut w = vec![0f32; n_mels * N_FREQ];
    for i in 0..n_mels {
        let (lo, mid, hi) = (freqs[i], freqs[i + 1], freqs[i + 2]);
        let enorm = 2.0 / (hi - lo);
        for (j, &f) in fftfreqs.iter().enumerate() {
            let lower = (f - lo) / (mid - lo);
            let upper = (hi - f) / (hi - mid);
            w[i * N_FREQ + j] = (lower.min(upper).max(0.0) * enorm) as f32;
        }
    }
    w
}

/// STFT frames of `n` samples after the tail padding, all of which enter the max
pub fn stft_frames(samples: usize) -> usize {
    (samples + TAIL_PAD) / HOP + 1
}

/// Frames of real audio in the 3000-frame window (`num_frames` of the alignment pass is
/// derived from the window duration instead, as faster-whisper does)
pub fn content_frames(samples: usize) -> usize {
    (stft_frames(samples) - 2).min(MEL_FRAMES)
}

/// The CPU reference: log-mel features `[n_mels, 3000]` of one window, in f64 internally
pub fn log_mel(audio: &[f32], n_mels: usize) -> Vec<f32> {
    let mut x: Vec<f64> = audio.iter().map(|&v| f64::from(v)).collect();
    x.extend(std::iter::repeat_n(0.0, TAIL_PAD));
    let half = N_FFT / 2;
    let len = x.len() as isize;
    // reflect padding, numpy `mode="reflect"` (edge sample not repeated)
    let at = |i: isize| -> f64 {
        let mut j = i - half as isize;
        if j < 0 {
            j = -j;
        }
        if j >= len {
            j = 2 * (len - 1) - j;
        }
        x[j.clamp(0, len - 1) as usize]
    };
    let frames = stft_frames(audio.len());
    let basis: Vec<f64> = dft_basis().iter().map(|&v| f64::from(v)).collect();
    let filters = mel_filters(n_mels);
    let used = frames - 1;
    let mut log_spec = vec![0f64; n_mels * used];
    let mut frame = vec![0f64; N_FFT];
    for t in 0..used {
        for (n, f) in frame.iter_mut().enumerate() {
            *f = at((t * HOP + n) as isize);
        }
        let power: Vec<f64> = (0..N_FREQ)
            .map(|k| {
                let dot = |row: usize| -> f64 {
                    basis[row * N_FFT..(row + 1) * N_FFT]
                        .iter()
                        .zip(&frame)
                        .map(|(b, f)| b * f)
                        .sum()
                };
                let (re, im) = (dot(k), dot(N_FREQ + k));
                re * re + im * im
            })
            .collect();
        for m in 0..n_mels {
            let e: f64 = filters[m * N_FREQ..(m + 1) * N_FREQ]
                .iter()
                .zip(&power)
                .map(|(&w, p)| f64::from(w) * p)
                .sum();
            log_spec[m * used + t] = e.max(1e-10).log10();
        }
    }
    let max = log_spec.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let keep = (used - 1).min(MEL_FRAMES);
    let mut out = vec![0f32; n_mels * MEL_FRAMES];
    for m in 0..n_mels {
        for t in 0..keep {
            let v = log_spec[m * used + t].max(max - 8.0);
            out[m * MEL_FRAMES + t] = ((v + 4.0) / 4.0) as f32;
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(serde::Deserialize)]
    struct Case {
        n_mels: usize,
        samples: usize,
        scale: f64,
        silence: usize,
        frames: usize,
        filters: Vec<f32>,
        features: Vec<f32>,
    }

    #[derive(serde::Deserialize)]
    struct Fixture {
        cases: Vec<Case>,
    }

    /// The deterministic test signal `py/make_fixtures.py` feeds faster-whisper
    pub(crate) fn test_signal(n: usize, scale: f64, silence: usize) -> Vec<f32> {
        (0..n)
            .map(|i| {
                if i < silence {
                    return 0.0;
                }
                let t = i as f64 / SAMPLE_RATE as f64;
                let env = (i % 97) as f64 / 97.0;
                (scale
                    * (0.5 * (2.0 * PI * 440.0 * t).sin()
                        + 0.25 * env * (2.0 * PI * 1234.5 * t + 0.3).sin())) as f32
            })
            .collect()
    }

    fn fixture() -> Vec<Case> {
        let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/mel.json");
        let f: Fixture = crate::error::read_json(&p).expect("tests/fixtures/mel.json");
        f.cases
    }

    #[test]
    fn filters_match_faster_whisper() {
        for f in fixture() {
            filters_case(&f);
        }
    }

    fn filters_case(f: &Case) {
        let ours = mel_filters(f.n_mels);
        assert_eq!(ours.len(), f.filters.len());
        let worst = ours
            .iter()
            .zip(&f.filters)
            .map(|(a, b)| (a - b).abs())
            .fold(0f32, f32::max);
        assert!(worst < 1e-7, "max filter difference {worst}");
    }

    #[test]
    fn features_match_faster_whisper() {
        for f in fixture() {
            features_case(&f);
        }
    }

    fn features_case(f: &Case) {
        let audio = test_signal(f.samples, f.scale, f.silence);
        let ours = log_mel(&audio, f.n_mels);
        assert_eq!(content_frames(f.samples), f.frames);
        // faster-whisper's own features are float32 throughout; 2e-4 in (x + 4) / 4 units
        // is 8e-4 in log10 power, far below what moves a token
        let mut worst = 0f32;
        for m in 0..f.n_mels {
            for t in 0..MEL_FRAMES {
                let want = if t < f.frames {
                    f.features[m * f.frames + t]
                } else {
                    0.0
                };
                worst = worst.max((ours[m * MEL_FRAMES + t] - want).abs());
            }
        }
        assert!(worst < 2e-4, "max feature difference {worst}");
    }

    #[test]
    fn basis_is_the_windowed_dft() {
        let b = dft_basis();
        let w = hann();
        // bin 0 is the window itself, bin N/2 alternates sign, imaginary rows of 0 and N/2 vanish
        for n in 0..N_FFT {
            assert!((f64::from(b[n]) - w[n]).abs() < 1e-7);
            let nyq = f64::from(b[(N_FREQ - 1) * N_FFT + n]);
            let sign = if n % 2 == 0 { 1.0 } else { -1.0 };
            assert!((nyq - sign * w[n]).abs() < 1e-6);
            assert!(b[N_FREQ * N_FFT + n].abs() < 1e-7);
        }
    }

    #[test]
    fn frame_counts() {
        // a full 30 s window keeps 3000 frames; one second keeps 100
        assert_eq!(content_frames(WINDOW_SAMPLES), MEL_FRAMES);
        assert_eq!(content_frames(SAMPLE_RATE), 100);
    }
}
