//! Silero's STFT: the model holds it as a convolution with a 258 x 256 basis, which is exactly a
//! periodic-Hann-windowed forward DFT, so it runs as the Hann window and a 256-point real FFT
//! (`realfft`), after a check at load that the basis is that transform.
//!
//! Docs: <https://docs.rs/realfft/3.5.1/realfft/trait.RealToComplex.html>

use std::sync::Arc;

use realfft::{RealFftPlanner, RealToComplex};

use super::{BINS, FILTER, HOP, INPUT, REFLECT_PAD, STFT_FRAMES};
use crate::error::VadError;

/// The STFT of a window: its analysis window and the FFT plan.
pub(super) struct Stft {
    /// The basis's first (zero-frequency) row: a periodic Hann.
    pub(super) window: Vec<f32>,
    /// The 256-point real FFT.
    fft: Arc<dyn RealToComplex<f32>>,
}

impl Stft {
    /// The STFT the model's `basis` (`[2 * BINS, FILTER]`, real rows then imaginary rows) holds.
    ///
    /// # Errors
    ///
    /// A basis that is not a periodic-Hann-windowed DFT.
    pub(super) fn from_basis(basis: &[f32]) -> Result<Self, String> {
        Ok(Self {
            window: hann_dft_window(basis)?,
            fft: RealFftPlanner::<f32>::new().plan_fft_forward(FILTER),
        })
    }

    /// The STFT magnitude of each window, `[windows, STFT_FRAMES, BINS]`, channels last for the
    /// convolutions: each frame of the right-reflect-padded window through the Hann window and the
    /// real FFT, then `sqrt(re² + im²)` per bin as the model computes it.
    pub(super) fn magnitude(&self, windows: &[f32]) -> Result<Vec<f32>, VadError> {
        let count = windows.len() / INPUT;
        let mut out = vec![0.0; count * STFT_FRAMES * BINS];
        let mut padded = [0.0f32; INPUT + REFLECT_PAD];
        let mut frame = self.fft.make_input_vec();
        let mut spectrum = self.fft.make_output_vec();
        let mut scratch = self.fft.make_scratch_vec();
        for (window, out) in windows
            .as_chunks::<INPUT>()
            .0
            .iter()
            .zip(out.as_chunks_mut::<{ STFT_FRAMES * BINS }>().0)
        {
            padded[..INPUT].copy_from_slice(window);
            for offset in 0..REFLECT_PAD {
                // Reflection excludes the edge sample, as `ReflectionPad1d` does.
                padded[INPUT + offset] = window[INPUT - 2 - offset];
            }
            for (step, bins) in out.as_chunks_mut::<BINS>().0.iter_mut().enumerate() {
                let samples = &padded[step * HOP..step * HOP + FILTER];
                for ((x, sample), w) in frame.iter_mut().zip(samples).zip(&self.window) {
                    *x = sample * w;
                }
                self.fft
                    .process_with_scratch(&mut frame, &mut spectrum, &mut scratch)
                    .map_err(|e| VadError::Runtime(format!("STFT: {e}")))?;
                for (bin, z) in bins.iter_mut().zip(&spectrum) {
                    *bin = (z.re * z.re + z.im * z.im).sqrt();
                }
            }
        }
        Ok(out)
    }
}

/// Largest difference allowed between the model's basis and the Hann-windowed DFT rebuilt from its
/// first row: the faster-whisper 1.2.1 file is within 6e-8 (FP32 rounding of `w · cos`).
const BASIS_TOLERANCE: f64 = 1e-6;

/// The analysis window of `basis` (`[2 * BINS, FILTER]`, real rows then imaginary rows), after
/// checking that the basis is that window times the forward DFT (`cos`, `-sin`) and that the window
/// is a periodic Hann: what lets the STFT run as a windowed real FFT.
fn hann_dft_window(basis: &[f32]) -> Result<Vec<f32>, String> {
    let n = FILTER as f64;
    let window: Vec<f32> = basis[..FILTER].to_vec();
    let mut worst = 0.0f64;
    for (i, w) in window.iter().enumerate() {
        let hann = 0.5 - 0.5 * (std::f64::consts::TAU * i as f64 / n).cos();
        worst = worst.max((f64::from(*w) - hann).abs());
    }
    for k in 0..BINS {
        for (i, w) in window.iter().enumerate() {
            let phase = std::f64::consts::TAU * ((k * i) % FILTER) as f64 / n;
            let w = f64::from(*w);
            let real = f64::from(basis[k * FILTER + i]);
            let imaginary = f64::from(basis[(BINS + k) * FILTER + i]);
            worst = worst
                .max((real - w * phase.cos()).abs())
                .max((imaginary + w * phase.sin()).abs());
        }
    }
    if worst > BASIS_TOLERANCE {
        return Err(format!(
            "the STFT basis is not a periodic Hann-windowed DFT (off by {worst:e})"
        ));
    }
    Ok(window)
}

#[cfg(test)]
mod tests {
    use super::super::synthetic::{Lcg, hann_dft_basis, model, signal, synthetic_onnx_with};
    use super::super::{BINS, FILTER, HOP, INPUT, REFLECT_PAD, STFT_FRAMES, SileroV6};

    #[test]
    fn a_basis_that_is_not_a_hann_windowed_dft_is_refused() {
        // The STFT runs as a Hann-windowed FFT, which is only that product for this basis.
        let mut basis = hann_dft_basis();
        basis[3 * FILTER + 17] += 1e-3;
        let err = SileroV6::from_onnx(&synthetic_onnx_with(None, basis)).err();
        assert!(
            err.as_deref().is_some_and(|e| e.contains("Hann")),
            "{err:?}"
        );
        let mut rng = Lcg(3);
        let random = (0..2 * BINS * FILTER).map(|_| rng.next() * 0.05).collect();
        assert!(SileroV6::from_onnx(&synthetic_onnx_with(None, random)).is_err());
    }

    #[test]
    fn the_fft_magnitudes_are_the_windowed_dft_of_each_frame() {
        // Against an f64 DFT of the right-reflect-padded window, frame by frame.
        let m = model();
        let pcm = signal(3);
        let windows: Vec<f32> = pcm[..2 * INPUT].to_vec();
        let got = m.weights.stft.magnitude(&windows).unwrap();
        let basis = hann_dft_basis();
        let mut worst = 0.0f64;
        for (w, window) in windows.chunks_exact(INPUT).enumerate() {
            let mut padded = window.to_vec();
            padded.extend((0..REFLECT_PAD).map(|o| window[INPUT - 2 - o]));
            for frame in 0..STFT_FRAMES {
                let x = &padded[frame * HOP..frame * HOP + FILTER];
                for k in 0..BINS {
                    let dot = |row: usize| -> f64 {
                        basis[row * FILTER..(row + 1) * FILTER]
                            .iter()
                            .zip(x)
                            .map(|(b, x)| f64::from(*b) * f64::from(*x))
                            .sum()
                    };
                    let want = dot(k).hypot(dot(BINS + k));
                    let have = f64::from(got[(w * STFT_FRAMES + frame) * BINS + k]);
                    worst = worst.max((have - want).abs() / want.max(1.0));
                }
            }
        }
        assert!(worst < 1e-5, "worst magnitude error {worst}");
    }
}
