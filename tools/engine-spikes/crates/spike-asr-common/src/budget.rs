//! Analytic PCIe byte budgets per audio hour (S12), to set against the `nsys` totals.
//! Formulas only; the measured numbers come from `py/nsys_memcpy_totals.py`.

use serde::Serialize;

const SECONDS_PER_HOUR: f64 = 3600.0;
const SAMPLE_RATE: f64 = 16_000.0;
/// Mel frames per second (10 ms hop).
const FRAMES_PER_S: f64 = 100.0;
/// Frames of one 10 s pyannote segmentation window.
const SEGMENTATION_FRAMES: f64 = 589.0;
/// Plan budget: s16 PCM once, times 1.05 for page tails, bytes per audio hour.
pub const H2D_BUDGET_BYTES: f64 = 121_000_000.0;

/// Bytes per audio hour of each upload kind.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct H2dBytes {
    /// f32 PCM windows (what speakrs uploads today, before window overlap).
    pub pcm_f32: f64,
    /// s16 PCM (the target, uploaded once).
    pub pcm_s16: f64,
    /// f32 log-mel features with `mel_bins` bands (scriptrs, CT2).
    pub features_f32: f64,
}

/// H2D bytes per audio hour.
#[must_use]
pub fn h2d_per_audio_hour(mel_bins: usize) -> H2dBytes {
    H2dBytes {
        pcm_f32: SAMPLE_RATE * 4.0 * SECONDS_PER_HOUR,
        pcm_s16: SAMPLE_RATE * 2.0 * SECONDS_PER_HOUR,
        features_f32: FRAMES_PER_S * SECONDS_PER_HOUR * mel_bins as f64 * 4.0,
    }
}

/// D2H bytes per audio hour of each result kind.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct D2hBytes {
    /// speakrs segmentation posteriors, `[frames, 7]` f32 per window.
    pub segmentation_posteriors: f64,
    /// 256-d f32 embeddings, `speaker_slots` per window.
    pub embeddings: f64,
    /// CT2 alignment matrix, `tokens_per_window x 1500` f32 per 30 s window.
    pub whisper_alignment: f64,
}

/// D2H bytes per audio hour for a window `step_s` apart (1 s `Cuda`, 2 s `CudaFast`).
#[must_use]
pub fn d2h_per_audio_hour(step_s: f64, speaker_slots: usize, tokens_per_window: usize) -> D2hBytes {
    let windows = SECONDS_PER_HOUR / step_s;
    D2hBytes {
        segmentation_posteriors: windows * SEGMENTATION_FRAMES * 7.0 * 4.0,
        embeddings: windows * speaker_slots as f64 * 256.0 * 4.0,
        whisper_alignment: SECONDS_PER_HOUR / 30.0 * tokens_per_window as f64 * 1500.0 * 4.0,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pcm_and_feature_uploads_match_hand_arithmetic() {
        let h = h2d_per_audio_hour(128);
        assert_eq!(h.pcm_f32, 230_400_000.0);
        assert_eq!(h.pcm_s16, 115_200_000.0);
        assert_eq!(h.features_f32, 184_320_000.0);
        assert_eq!(h2d_per_audio_hour(80).features_f32, 115_200_000.0);
        assert!(
            h.pcm_s16 <= H2D_BUDGET_BYTES,
            "s16 PCM is inside the 121 MB budget"
        );
        assert!(h.pcm_f32 > H2D_BUDGET_BYTES);
    }

    #[test]
    fn result_downloads_scale_with_window_step_and_tokens() {
        let d = d2h_per_audio_hour(1.0, 3, 100);
        assert_eq!(d.segmentation_posteriors, 3600.0 * 589.0 * 7.0 * 4.0);
        assert_eq!(d.embeddings, 3600.0 * 3.0 * 256.0 * 4.0);
        assert_eq!(d.whisper_alignment, 120.0 * 100.0 * 1500.0 * 4.0);
        assert_eq!(
            d2h_per_audio_hour(2.0, 3, 100).segmentation_posteriors,
            d.segmentation_posteriors / 2.0
        );
    }
}
