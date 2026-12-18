//! How many bytes speakrs uploads for one recording, estimated from its window geometry.
//!
//! speakrs issues its own host-to-device copies from the caller's pageable slice, so the engine
//! cannot count them at the call. Per batch of windows it uploads one span of
//! PCM for segmentation and one for embedding, and unfolds the overlapping windows on the
//! device. The estimate is reported through `TransferMeter` with `HostMemory::Upstream`; M1
//! checks it against `nsys --trace=cuda` totals once, and a difference above 5% is a lane red.

use crate::embed::WINDOW_SAMPLES;

const BYTES_PER_SAMPLE: u64 = 4;

/// What one recording costs in uploads.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct UpstreamTransfer {
    /// Bytes uploaded for segmentation.
    pub segmentation_bytes: u64,
    /// Bytes uploaded for embedding.
    pub embedding_bytes: u64,
    /// Copies issued (one per batch per model).
    pub copies: u64,
}

impl UpstreamTransfer {
    /// Total bytes.
    #[must_use]
    pub(crate) const fn bytes(&self) -> u64 {
        self.segmentation_bytes + self.embedding_bytes
    }
}

/// The geometry the estimate needs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Geometry {
    /// Samples between two window starts (1 s or 2 s at 16 kHz).
    pub step_samples: usize,
    /// Windows per upload batch (from the tune file; M0 row S1).
    pub batch_windows: usize,
}

/// Estimates the uploads of a recording of `samples` samples.
#[must_use]
pub(crate) fn estimate(samples: usize, geometry: Geometry) -> UpstreamTransfer {
    let step = geometry.step_samples.max(1);
    let batch = geometry.batch_windows.max(1);
    // A recording shorter than one window is one (zero-padded) window.
    let windows = samples.saturating_sub(WINDOW_SAMPLES).div_ceil(step) + 1;
    let mut span_samples: u64 = 0;
    let mut batches: u64 = 0;
    let mut first = 0;
    while first < windows {
        let n = batch.min(windows - first);
        let start = first * step;
        let end = (start + (n - 1) * step + WINDOW_SAMPLES).min(samples.max(1));
        span_samples += (end - start.min(end)) as u64;
        batches += 1;
        first += n;
    }
    let bytes = span_samples * BYTES_PER_SAMPLE;
    UpstreamTransfer {
        segmentation_bytes: bytes,
        embedding_bytes: bytes,
        copies: batches * 2,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const GEO: Geometry = Geometry {
        step_samples: 16_000,
        batch_windows: 32,
    };

    #[test]
    fn a_short_recording_uploads_itself_once_per_model() {
        let t = estimate(80_000, GEO);
        assert_eq!(t.segmentation_bytes, 80_000 * 4);
        assert_eq!(t.embedding_bytes, 80_000 * 4);
        assert_eq!(t.copies, 2);
    }

    #[test]
    fn a_long_recording_uploads_about_its_own_size_plus_batch_overlap() {
        let hour = 3600 * 16_000;
        let t = estimate(hour, GEO);
        let own = hour as u64 * 4;
        assert!(t.segmentation_bytes >= own);
        // A batch of 32 one-second steps spans 32 + 9 s of audio: 41/32 of its own size.
        assert!(t.segmentation_bytes < own * 13 / 10, "{t:?}");
        assert!(t.copies > 2);
    }

    #[test]
    fn the_total_is_both_models() {
        let t = estimate(400_000, GEO);
        assert_eq!(t.bytes(), t.segmentation_bytes + t.embedding_bytes);
    }
}
