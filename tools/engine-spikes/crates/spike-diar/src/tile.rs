//! The v4 embedding window rule, ported from `fit_to_window` / `embed_waveform` in
//! `v0.6.1:backend/app/services/native_embedding_client.py` so speakrs embeddings are produced from the
//! same audio the sidecar embeds today.
//!
//! * Shorter than one model window (10 s = 160 000 samples): the clip is repeated until it fills
//!   the window (zero padding would pool silence).
//! * One window or longer: evenly spaced full windows, at most [`MAX_TILES`]; the last window is
//!   the clip's final 160 000 samples.
//!
//! The per-tile embeddings are L2-normalised, averaged and normalised again by the caller
//! ([`pool`]).

use spike_common::stats::l2_normalise;

/// The embedding model's window: 10 s at 16 kHz.
pub const WINDOW_SAMPLES: usize = 160_000;

/// Upper bound on tiles per clip (`NATIVE_EMBEDDING_MAX_TILES`).
pub const MAX_TILES: usize = 60;

/// Split a waveform into windows of exactly [`WINDOW_SAMPLES`]; empty input gives no windows.
#[must_use]
pub fn fit_to_window(samples: &[f32]) -> Vec<Vec<f32>> {
    if samples.is_empty() {
        return Vec::new();
    }
    if samples.len() < WINDOW_SAMPLES {
        let repeated: Vec<f32> = samples
            .iter()
            .copied()
            .cycle()
            .take(WINDOW_SAMPLES)
            .collect();
        return vec![repeated];
    }
    let count = (samples.len() / WINDOW_SAMPLES).clamp(1, MAX_TILES);
    let last_start = samples.len() - WINDOW_SAMPLES;
    (0..count)
        .map(|i| {
            // numpy: np.linspace(0, last_start, count).astype(int) truncates toward zero
            let start = if count == 1 {
                0
            } else {
                last_start * i / (count - 1)
            };
            samples[start..start + WINDOW_SAMPLES].to_vec()
        })
        .collect()
}

/// Mean of the L2-normalised vectors, L2-normalised; `None` when nothing usable remains.
#[must_use]
pub fn pool(vectors: &[Vec<f32>]) -> Option<Vec<f32>> {
    let mut sum: Option<Vec<f32>> = None;
    let mut used = 0_u32;
    for vector in vectors {
        let mut unit = vector.clone();
        if !l2_normalise(&mut unit) {
            continue;
        }
        let total = sum.get_or_insert_with(|| vec![0.0; unit.len()]);
        if total.len() != unit.len() {
            return None;
        }
        total.iter_mut().zip(&unit).for_each(|(t, u)| *t += *u);
        used += 1;
    }
    let mut pooled = sum?;
    pooled.iter_mut().for_each(|v| *v /= used as f32);
    l2_normalise(&mut pooled).then_some(pooled)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_short_clip_is_repeated_to_fill_one_window() {
        let tiles = fit_to_window(&[1.0, 2.0, 3.0]);
        assert_eq!(tiles.len(), 1);
        assert_eq!(tiles[0].len(), WINDOW_SAMPLES);
        assert_eq!(&tiles[0][..7], &[1.0, 2.0, 3.0, 1.0, 2.0, 3.0, 1.0]);
    }

    #[test]
    fn exactly_one_window_is_taken_whole() {
        let clip: Vec<f32> = (0..WINDOW_SAMPLES).map(|i| i as f32).collect();
        let tiles = fit_to_window(&clip);
        assert_eq!(tiles.len(), 1);
        assert_eq!(tiles[0], clip);
    }

    #[test]
    fn a_long_clip_gets_evenly_spaced_windows_ending_on_the_last_samples() {
        // 2.5 windows -> 2 tiles at starts 0 and len - WINDOW (numpy linspace(0, 240000, 2))
        let len = WINDOW_SAMPLES * 5 / 2;
        let clip: Vec<f32> = (0..len).map(|i| i as f32).collect();
        let tiles = fit_to_window(&clip);
        assert_eq!(tiles.len(), 2);
        assert!((tiles[0][0] - 0.0).abs() < f32::EPSILON);
        assert!((tiles[1][0] - (len - WINDOW_SAMPLES) as f32).abs() < f32::EPSILON);
    }

    #[test]
    fn tile_count_is_capped() {
        let clip = vec![0.1_f32; WINDOW_SAMPLES * (MAX_TILES + 5)];
        assert_eq!(fit_to_window(&clip).len(), MAX_TILES);
    }

    #[test]
    fn pooling_normalises_then_averages_then_normalises() {
        let pooled = pool(&[vec![3.0, 0.0], vec![0.0, 5.0], vec![0.0, 0.0]]).unwrap();
        let expected = std::f32::consts::FRAC_1_SQRT_2;
        assert!((pooled[0] - expected).abs() < 1e-6);
        assert!((pooled[1] - expected).abs() < 1e-6);
        assert!(pool(&[vec![0.0, 0.0]]).is_none());
    }
}
