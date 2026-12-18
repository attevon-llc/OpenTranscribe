//! The constant tables of the log-mel: the periodic Hann window, the Slaney mel filterbank and the
//! windowed DFT basis the device multiplies frames by.
//!
//! Every table is computed in f64 and, for the device, rounded to f32 once.

use std::f64::consts::PI;

use super::{BINS, MelError, N_FFT, SAMPLE_RATE, check_mel_bins};

/// The periodic Hann window of 400 taps: `np.hanning(401)[:-1]`, faster-whisper's window
/// (`feature_extractor.py:211`), equal to `torch.hann_window(400)`.
#[must_use]
pub(crate) fn hann() -> Vec<f64> {
    (0..N_FFT)
        .map(|n| 0.5 - 0.5 * (2.0 * PI * n as f64 / N_FFT as f64).cos())
        .collect()
}

/// `cos` and `sin` of `2π m / 400` for `m` in `0..400`: the DFT's twiddles, indexed by
/// `(k · n) mod 400`, so no argument grows past one turn.
#[must_use]
pub(crate) fn twiddles() -> (Vec<f64>, Vec<f64>) {
    (0..N_FFT)
        .map(|m| {
            let angle = 2.0 * PI * m as f64 / N_FFT as f64;
            (angle.cos(), angle.sin())
        })
        .unzip()
}

/// faster-whisper's Slaney-scale, Slaney-normalised filterbank, `[n_mels][201]`
/// (`FeatureExtractor.get_mel_filters`, `feature_extractor.py:24-63`), in f64 as it computes it
/// before its `astype("float32")`. `transformers`' `mel_filter_bank(norm="slaney",
/// mel_scale="slaney")` is the same filterbank.
///
/// # Errors
///
/// [`MelError::MelBins`] for a count that is not a filterbank.
pub(crate) fn mel_filters(n_mels: usize) -> Result<Vec<f64>, MelError> {
    check_mel_bins(n_mels)?;
    let fft_freqs: Vec<f64> = (0..BINS)
        .map(|k| k as f64 * f64::from(SAMPLE_RATE) / N_FFT as f64)
        .collect();
    // np.linspace(0, max_mel, n_mels + 2): `i · step`, with the endpoint set exactly.
    let max_mel = 45.245_640_471_924_965;
    let step = max_mel / (n_mels + 1) as f64;
    let (f_min, f_sp) = (0.0, 200.0 / 3.0);
    let min_log_hz = 1000.0;
    let min_log_mel = (min_log_hz - f_min) / f_sp;
    let log_step = 6.4f64.ln() / 27.0;
    let freqs: Vec<f64> = (0..n_mels + 2)
        .map(|i| {
            let mel = if i == n_mels + 1 {
                max_mel
            } else {
                i as f64 * step
            };
            if mel >= min_log_mel {
                min_log_hz * (log_step * (mel - min_log_mel)).exp()
            } else {
                f_min + f_sp * mel
            }
        })
        .collect();
    let mut weights = vec![0.0; n_mels * BINS];
    for (m, row) in weights.chunks_exact_mut(BINS).enumerate() {
        let (left, centre, right) = (freqs[m], freqs[m + 1], freqs[m + 2]);
        let enorm = 2.0 / (right - left);
        for (w, f) in row.iter_mut().zip(&fft_freqs) {
            let lower = -(left - f) / (centre - left);
            let upper = (right - f) / (right - centre);
            *w = 0.0f64.max(lower.min(upper)) * enorm;
        }
    }
    Ok(weights)
}

/// A filterbank as one contiguous run of non-zero weights per mel bin (a Slaney filter is a
/// triangle), in f32: the device reads `count[m]` weights from `offset[m]` and multiplies them by
/// the powers of bins `first[m]..`.
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct SparseMel {
    /// Mel bins.
    pub n_mels: usize,
    /// First STFT bin of each filter.
    pub first: Vec<u32>,
    /// Non-zero weights of each filter.
    pub count: Vec<u32>,
    /// Where each filter's weights start in [`Self::weights`].
    pub offset: Vec<u32>,
    /// Every filter's weights, rounded once to f32.
    pub weights: Vec<f32>,
}

impl SparseMel {
    /// The sparse rows of [`mel_filters`].
    ///
    /// # Errors
    ///
    /// [`MelError::MelBins`] for a count that is not a filterbank.
    pub(crate) fn new(n_mels: usize) -> Result<Self, MelError> {
        let dense = mel_filters(n_mels)?;
        let mut sparse = Self {
            n_mels,
            first: Vec::with_capacity(n_mels),
            count: Vec::with_capacity(n_mels),
            offset: Vec::with_capacity(n_mels),
            weights: Vec::new(),
        };
        for row in dense.chunks_exact(BINS) {
            let first = row.iter().position(|w| *w > 0.0).unwrap_or(0);
            let last = row.iter().rposition(|w| *w > 0.0).map_or(first, |l| l + 1);
            sparse.first.push(first as u32);
            sparse.count.push((last - first) as u32);
            sparse.offset.push(sparse.weights.len() as u32);
            sparse
                .weights
                .extend(row[first..last].iter().map(|w| *w as f32));
        }
        Ok(sparse)
    }

    /// The filters back as a dense `[n_mels][201]` f32 matrix.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn dense(&self) -> Vec<f32> {
        let mut dense = vec![0.0; self.n_mels * BINS];
        for (m, row) in dense.chunks_exact_mut(BINS).enumerate() {
            let (first, count, offset) = (
                self.first[m] as usize,
                self.count[m] as usize,
                self.offset[m] as usize,
            );
            row[first..first + count].copy_from_slice(&self.weights[offset..offset + count]);
        }
        dense
    }
}

/// Rows of the DFT basis: the 201 cosine rows of bins 0..=200, then the 199 sine rows of bins
/// 1..=199 (the sines of bins 0 and 200 vanish at every tap), so the basis is square.
pub const BASIS_ROWS: usize = N_FFT;

/// The windowed DFT basis `[400][400]`, f64 rounded once to f32: row `k <= 200` is
/// `w[n] · cos(2π k n / 400)`, row `200 + k` (`1 <= k <= 199`) is `w[n] · sin(2π k n / 400)`, with
/// `w` the periodic Hann window. A frame of raw samples times its transpose is the real and
/// imaginary part of each one-sided bin, up to the sine's sign, which the power drops.
///
/// The window is folded in, so a sample meets one rounded constant instead of the rounded window
/// and then a rounded twiddle.
#[must_use]
pub(crate) fn dft_basis() -> Vec<f32> {
    let window = hann();
    let (cos, sin) = twiddles();
    let mut basis = Vec::with_capacity(BASIS_ROWS * N_FFT);
    for row in 0..BASIS_ROWS {
        let (k, table) = if row < BINS {
            (row, &cos)
        } else {
            (row - BINS + 1, &sin)
        };
        basis.extend((0..N_FFT).map(|n| (window[n] * table[(k * n) % N_FFT]) as f32));
    }
    basis
}

/// The power of bin `k` from one row of the frames-times-basis product (`[400]`, laid out as
/// [`dft_basis`]'s rows): `re² + im²`, with `im = 0` for bins 0 and 200.
#[cfg(test)]
#[must_use]
pub(crate) fn bin_power(row: &[f32], k: usize) -> f32 {
    let re = row[k];
    let im = if k == 0 || k == BINS - 1 {
        0.0
    } else {
        row[BINS + k - 1]
    };
    re * re + im * im
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sparse_rows_hold_every_non_zero_weight() {
        for n_mels in [80, 128] {
            let sparse = SparseMel::new(n_mels).unwrap();
            let dense = mel_filters(n_mels).unwrap();
            let back = sparse.dense();
            for (w, b) in dense.iter().zip(&back) {
                assert_eq!(*w as f32, *b);
            }
            assert!(sparse.count.iter().all(|c| *c > 0));
            // Triangles overlap their neighbours only: no filter is wider than a fifth of the bins.
            assert!(sparse.count.iter().all(|c| (*c as usize) < BINS / 5));
        }
        assert!(SparseMel::new(0).is_err());
        assert!(SparseMel::new(201).is_err());
    }

    #[test]
    fn the_basis_gives_the_dft_of_a_windowed_frame() {
        // A cosine at bin 7 and a sine at bin 31: only those bins (and their Hann neighbours)
        // carry power.
        let frame: Vec<f32> = (0..N_FFT)
            .map(|n| {
                let t = n as f64 / N_FFT as f64;
                ((2.0 * PI * 7.0 * t).cos() + 0.5 * (2.0 * PI * 31.0 * t).sin()) as f32
            })
            .collect();
        let basis = dft_basis();
        let row: Vec<f32> = basis
            .chunks_exact(N_FFT)
            .map(|b| b.iter().zip(&frame).map(|(x, y)| x * y).sum())
            .collect();
        let power: Vec<f32> = (0..BINS).map(|k| bin_power(&row, k)).collect();
        // Hann at bin 7 of an on-bin cosine: N/4 = 100 in amplitude.
        assert!((power[7] - 100.0f32.powi(2)).abs() < 1e-2, "{}", power[7]);
        assert!((power[31] - 50.0f32.powi(2)).abs() < 1e-2, "{}", power[31]);
        assert!((power[6] - 50.0f32.powi(2)).abs() < 1e-2, "{}", power[6]);
        assert!(power[20] < 1e-6 && power[100] < 1e-6);
    }
}
