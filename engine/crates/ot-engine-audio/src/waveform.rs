//! The stored waveforms, computed while the audio passes through the decoder.
//!
//! The oracle is `WaveformGenerator.generate_from_16khz_wav` in
//! `v0.6.1:backend/app/tasks/transcription/waveform_generator.py`: the 16 kHz signal is taken to 22 050 Hz,
//! cut into `target` equal chunks, each chunk reduced to its RMS, and the result scaled to 0..=255
//! by the loudest chunk, for three targets (500, 1000, 2000). Resampling preserves a band-limited
//! signal's energy, so the chunk RMS is read directly from the 16 kHz samples; the chunk edges are
//! mapped back from the 22 050 Hz index with the exact ratio 320/441.
//!
//! [`EnergyEnvelope`] keeps the sum of squares per bucket of samples, with at most
//! [`MAX_BUCKETS`] buckets: when the table is full, neighbouring buckets are merged and the bucket
//! doubles. Memory is bounded (256 KiB) for any duration, a recording shorter than the table
//! allows keeps one bucket per sample and is exact, and a long one has chunks far wider than a
//! bucket.

/// The three stored resolutions.
pub const RESOLUTIONS: [usize; 3] = [500, 1000, 2000];

/// The rate the stored waveforms are expressed in (`WAVEFORM_SAMPLE_RATE` in the generator).
pub const WAVEFORM_SAMPLE_RATE: u32 = 22_050;

/// Largest number of buckets the envelope keeps; even, so merging pairs is exact.
pub const MAX_BUCKETS: usize = 32_768;

const SOURCE_RATE_NUM: u64 = 320; // 16 000 / 50
const TARGET_RATE_NUM: u64 = 441; // 22 050 / 50

/// One stored resolution, the shape of one `waveform_<n>` entry.
#[derive(Debug, Clone, PartialEq)]
pub struct Waveform {
    /// Number of points (500, 1000 or 2000).
    pub resolution: usize,
    /// Points scaled to 0..=255.
    pub data: Vec<u8>,
    /// Duration of the recording in seconds, as the generator reports it.
    pub duration_s: f64,
}

/// Sum of squares per bucket, built block by block.
#[derive(Debug, Clone)]
pub struct EnergyEnvelope {
    bucket: u64,
    sums: Vec<f64>,
    partial_sum: f64,
    partial_n: u64,
    total: u64,
}

impl Default for EnergyEnvelope {
    fn default() -> Self {
        Self::new()
    }
}

impl EnergyEnvelope {
    /// An empty envelope.
    pub fn new() -> Self {
        Self {
            bucket: 1,
            sums: Vec::new(),
            partial_sum: 0.0,
            partial_n: 0,
            total: 0,
        }
    }

    /// Adds one block of s16 samples.
    pub fn push(&mut self, block: &[i16]) {
        for &s in block {
            let x = f64::from(s) / 32768.0;
            self.partial_sum += x * x;
            self.partial_n += 1;
            if self.partial_n == self.bucket {
                self.close_bucket();
            }
        }
        self.total += block.len() as u64;
    }

    fn close_bucket(&mut self) {
        self.sums.push(self.partial_sum);
        self.partial_sum = 0.0;
        self.partial_n = 0;
        if self.sums.len() == MAX_BUCKETS {
            self.sums = self
                .sums
                .chunks_exact(2)
                .map(|pair| pair[0] + pair[1])
                .collect();
            self.bucket *= 2;
        }
    }

    /// Samples seen so far.
    pub fn len_samples(&self) -> u64 {
        self.total
    }

    /// The three stored resolutions; `None` for an empty recording.
    pub fn finish(self) -> Option<Vec<Waveform>> {
        if self.total == 0 {
            return None;
        }
        let total22 = (self.total * TARGET_RATE_NUM).div_ceil(SOURCE_RATE_NUM);
        let profile = Profile::new(&self);
        let duration_s = total22 as f64 / f64::from(WAVEFORM_SAMPLE_RATE);
        let waveforms = RESOLUTIONS
            .iter()
            .map(|&target| {
                let raw = if total22 as usize <= target {
                    profile.interpolated(total22, target)
                } else {
                    profile.chunked(total22, target)
                };
                Waveform {
                    resolution: target,
                    data: normalise(&raw),
                    duration_s,
                }
            })
            .collect();
        Some(waveforms)
    }
}

/// The cumulative energy at bucket edges, for reading it at any position.
struct Profile {
    edges: Vec<f64>,
    cumulative: Vec<f64>,
    /// Bucket sums, kept for the per-sample branch of very short recordings.
    sums: Vec<f64>,
    bucket: u64,
    total: u64,
}

impl Profile {
    fn new(envelope: &EnergyEnvelope) -> Self {
        let mut sums = envelope.sums.clone();
        let mut edges = vec![0.0];
        let mut cumulative = vec![0.0];
        let (mut edge, mut energy) = (0.0, 0.0);
        let partial =
            (envelope.partial_n > 0).then_some((envelope.partial_n, envelope.partial_sum));
        let buckets = sums.iter().map(|&s| (envelope.bucket, s)).chain(partial);
        for (n, sum) in buckets {
            edge += n as f64;
            energy += sum;
            edges.push(edge);
            cumulative.push(energy);
        }
        sums.extend(partial.map(|(_, s)| s));
        Self {
            edges,
            cumulative,
            sums,
            bucket: envelope.bucket,
            total: envelope.total,
        }
    }

    /// Energy in samples `0..pos`, spread evenly inside a bucket.
    fn energy_before(&self, pos: f64) -> f64 {
        let k = self.edges.partition_point(|&e| e <= pos).saturating_sub(1);
        let Some(&next_edge) = self.edges.get(k + 1) else {
            return self.cumulative.last().copied().unwrap_or(0.0);
        };
        let width = next_edge - self.edges[k];
        let within = (pos - self.edges[k]) / width;
        self.cumulative[k] + within * (self.cumulative[k + 1] - self.cumulative[k])
    }

    /// RMS per chunk of `total22 / target` samples at 22 050 Hz.
    fn chunked(&self, total22: u64, target: usize) -> Vec<f64> {
        let chunk = total22 as f64 / target as f64;
        let to_source = SOURCE_RATE_NUM as f64 / TARGET_RATE_NUM as f64;
        (0..target)
            .map(|i| {
                let start = (i as f64 * chunk) as u64;
                let end = (((i + 1) as f64 * chunk) as u64).min(total22);
                if start >= end {
                    return 0.0;
                }
                let (a, b) = (start as f64 * to_source, end as f64 * to_source);
                let mean = (self.energy_before(b) - self.energy_before(a)) / (b - a);
                mean.max(0.0).sqrt()
            })
            .collect()
    }

    /// The generator's branch for recordings with no more samples than points: linear
    /// interpolation of the absolute signal. Only reached for tiny recordings, where every bucket
    /// is one sample.
    fn interpolated(&self, total22: u64, target: usize) -> Vec<f64> {
        debug_assert_eq!(self.bucket, 1);
        let last_source = self.total.saturating_sub(1) as usize;
        let abs22: Vec<f64> = (0..total22)
            .map(|k| {
                let source =
                    ((k * SOURCE_RATE_NUM) as f64 / TARGET_RATE_NUM as f64).round() as usize;
                self.sums
                    .get(source.min(last_source))
                    .copied()
                    .unwrap_or(0.0)
                    .sqrt()
            })
            .collect();
        let span = (total22 - 1) as f64;
        (0..target)
            .map(|j| {
                let at = if target > 1 {
                    j as f64 * span / (target - 1) as f64
                } else {
                    0.0
                };
                let lo = (at.floor() as usize).min(abs22.len() - 1);
                let hi = (lo + 1).min(abs22.len() - 1);
                abs22[lo] + (abs22[hi] - abs22[lo]) * (at - lo as f64)
            })
            .collect()
    }
}

/// `_normalize_waveform`: scale to the loudest point, truncating toward zero.
fn normalise(values: &[f64]) -> Vec<u8> {
    let max = values.iter().copied().fold(0.0, f64::max);
    if max > 0.0 {
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "0..=255 by construction"
        )]
        values.iter().map(|&v| (v / max * 255.0) as u8).collect()
    } else {
        vec![0; values.len()]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn envelope(samples: &[i16]) -> EnergyEnvelope {
        let mut e = EnergyEnvelope::new();
        for block in samples.chunks(16_000) {
            e.push(block);
        }
        e
    }

    #[test]
    fn empty_recordings_have_no_waveform() {
        assert!(EnergyEnvelope::new().finish().is_none());
    }

    #[test]
    fn a_constant_signal_is_flat_at_full_scale_with_the_generators_lengths() {
        let waves = envelope(&vec![1000; 160_000]).finish().unwrap();
        assert_eq!(
            waves.iter().map(|w| w.resolution).collect::<Vec<_>>(),
            RESOLUTIONS
        );
        for w in &waves {
            assert_eq!(w.data.len(), w.resolution);
            // truncation toward zero, as in the generator, can land on 254
            assert!(w.data.iter().all(|&v| v >= 254), "{:?}", &w.data[..5]);
            assert!((w.duration_s - 10.0).abs() < 1e-3);
        }
    }

    #[test]
    fn silence_is_all_zero() {
        let waves = envelope(&vec![0; 50_000]).finish().unwrap();
        assert!(waves.iter().all(|w| w.data.iter().all(|&v| v == 0)));
    }

    #[test]
    fn memory_is_bounded_and_a_long_recording_keeps_its_shape() {
        // 3 hours of a signal that gets louder every minute.
        let mut e = EnergyEnvelope::new();
        for second in 0..(3 * 3600u32) {
            let amplitude = i16::try_from(500 + (second / 60) * 100).unwrap();
            e.push(&vec![amplitude; 16_000]);
            assert!(e.sums.len() < MAX_BUCKETS);
        }
        assert!(e.bucket > 1);
        let waves = e.finish().unwrap();
        let large = &waves[2].data;
        assert_eq!(large.len(), 2000);
        assert!(large[0] < 100 && *large.last().unwrap() >= 254);
        assert!(
            large
                .windows(2)
                .all(|w| u16::from(w[1]) + 1 >= u16::from(w[0])),
            "monotone up to rounding"
        );
    }

    #[test]
    fn tiny_recordings_take_the_interpolating_branch() {
        let waves = envelope(&[0, 8000, -8000, 0, 16000, -16000, 0])
            .finish()
            .unwrap();
        for w in &waves {
            assert_eq!(w.data.len(), w.resolution);
            assert_eq!(*w.data.iter().max().unwrap(), 255);
        }
    }
}
