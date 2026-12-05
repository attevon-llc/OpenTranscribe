//! Pure scoring maths of the voiceprint calibration spike: score distributions, equal error
//! rate, the threshold at a false-accept rate, top-2 lookup, FP16 index effects and band
//! decisions.
//!
//! Acceptance rule used throughout: a pair is accepted when its cosine **exceeds** the
//! threshold. A false accept is a different-speaker pair accepted; a false reject is a
//! same-speaker pair not accepted.

use half::f16;
use serde::Serialize;
use spike_common::stats::cosine;

/// One embedded window with its identity.
#[derive(Debug, Clone)]
pub struct Embedded {
    /// Global speaker id (AMI participant ids are global across meetings).
    pub speaker: String,
    /// Meeting the window came from.
    pub meeting: String,
    /// L2-normalised embedding.
    pub vector: Vec<f32>,
}

/// Cosine scores of same-speaker cross-meeting pairs and of different-speaker pairs.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct PairScores {
    /// Same speaker, different meeting.
    pub same: Vec<f64>,
    /// Different speaker.
    pub diff: Vec<f64>,
}

/// Score all same-speaker cross-meeting pairs and a deterministic even-stride sample of at most
/// `max_diff` different-speaker pairs.
#[must_use]
pub fn pair_scores(items: &[Embedded], max_diff: usize) -> PairScores {
    let mut scores = PairScores::default();
    let mut diff_pairs = Vec::new();
    for (i, a) in items.iter().enumerate() {
        for (j, b) in items.iter().enumerate().skip(i + 1) {
            if a.speaker == b.speaker {
                if a.meeting != b.meeting {
                    scores.same.extend(cosine(&a.vector, &b.vector));
                }
            } else {
                diff_pairs.push((i, j));
            }
        }
    }
    let stride = diff_pairs.len().div_ceil(max_diff.max(1)).max(1);
    scores.diff = diff_pairs
        .into_iter()
        .step_by(stride)
        .filter_map(|(i, j)| cosine(&items[i].vector, &items[j].vector))
        .collect();
    scores
}

/// Equal error rate and the threshold where the two error rates cross.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct Eer {
    /// `(FAR + FRR) / 2` at the crossing.
    pub eer: f64,
    /// Threshold at the crossing.
    pub threshold: f64,
}

/// False-accept rate of `diff` and false-reject rate of `same` at `threshold`.
#[must_use]
pub fn error_rates(same: &[f64], diff: &[f64], threshold: f64) -> (f64, f64) {
    let far = fraction(diff, |s| s > threshold);
    let frr = fraction(same, |s| s <= threshold);
    (far, frr)
}

fn fraction(values: &[f64], predicate: impl Fn(f64) -> bool) -> f64 {
    if values.is_empty() {
        return 0.0;
    }
    values.iter().filter(|v| predicate(**v)).count() as f64 / values.len() as f64
}

/// Equal error rate by sweeping every observed score as a threshold; `None` when either set is
/// empty.
#[must_use]
pub fn equal_error_rate(same: &[f64], diff: &[f64]) -> Option<Eer> {
    if same.is_empty() || diff.is_empty() {
        return None;
    }
    let mut thresholds: Vec<f64> = same.iter().chain(diff).copied().collect();
    thresholds.sort_by(f64::total_cmp);
    thresholds.dedup();
    thresholds
        .into_iter()
        .map(|t| {
            let (far, frr) = error_rates(same, diff, t);
            (
                (far - frr).abs(),
                Eer {
                    eer: (far + frr) / 2.0,
                    threshold: t,
                },
            )
        })
        .min_by(|a, b| a.0.total_cmp(&b.0))
        .map(|(_, eer)| eer)
}

/// The threshold at a target false-accept rate and the false-reject rate it costs.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct TauAtFar {
    /// Target false-accept rate.
    pub far_target: f64,
    /// Threshold: at most `far_target` of the different-speaker pairs score above it.
    pub tau: f64,
    /// Achieved false-accept rate (at most the target).
    pub far: f64,
    /// False-reject rate at `tau`.
    pub frr: f64,
}

/// Smallest threshold whose false-accept rate does not exceed `far_target`.
#[must_use]
pub fn tau_at_far(same: &[f64], diff: &[f64], far_target: f64) -> Option<TauAtFar> {
    if diff.is_empty() {
        return None;
    }
    let mut descending = diff.to_vec();
    descending.sort_by(|a, b| b.total_cmp(a));
    // Accepting only scores above descending[k] accepts at most k pairs.
    let allowed = (far_target * diff.len() as f64).floor() as usize;
    let tau = descending[allowed.min(descending.len() - 1)];
    let (far, frr) = error_rates(same, diff, tau);
    Some(TauAtFar {
        far_target,
        tau,
        far,
        frr,
    })
}

/// Index and score of the best two profiles for one query row of a score matrix.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Top2 {
    /// Best profile index and score.
    pub best: (usize, f32),
    /// Runner-up profile index and score.
    pub second: (usize, f32),
}

/// Top-2 per row of a row-major `rows x cols` score matrix; empty when `cols` is below 2 or the
/// matrix is too short.
#[must_use]
pub fn top2_per_row(scores: &[f32], rows: usize, cols: usize) -> Vec<Top2> {
    if cols < 2 || scores.len() < rows * cols {
        return Vec::new();
    }
    (0..rows)
        .map(|row| {
            let slice = &scores[row * cols..(row + 1) * cols];
            let mut best = (0_usize, f32::NEG_INFINITY);
            let mut second = (0_usize, f32::NEG_INFINITY);
            for (index, &score) in slice.iter().enumerate() {
                if score > best.1 {
                    second = best;
                    best = (index, score);
                } else if score > second.1 {
                    second = (index, score);
                }
            }
            Top2 { best, second }
        })
        .collect()
}

/// A match band, from the three thresholds at FAR 1%, 0.1% and 0.01%.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum Band {
    /// Above the FAR 0.01% threshold.
    High,
    /// Above the FAR 0.1% threshold.
    Medium,
    /// Above the FAR 1% threshold.
    Low,
    /// Below every threshold.
    None,
}

/// Band of a score given `(tau at 1%, tau at 0.1%, tau at 0.01%)`.
#[must_use]
pub fn band(score: f64, [tau_low, tau_medium, tau_high]: [f64; 3]) -> Band {
    if score > tau_high {
        Band::High
    } else if score > tau_medium {
        Band::Medium
    } else if score > tau_low {
        Band::Low
    } else {
        Band::None
    }
}

/// Round-trip a vector through FP16, as an FP16 index stores it.
#[must_use]
pub fn through_f16(vector: &[f32]) -> Vec<f32> {
    vector.iter().map(|v| f16::from_f32(*v).to_f32()).collect()
}

/// What storing the index (and the query) in FP16 does to the scores of every pair.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct Fp16Effect {
    /// Pairs compared.
    pub pairs: usize,
    /// Largest absolute cosine difference between the FP32 and FP16 scores.
    pub max_abs_diff: f64,
    /// Pairs whose band differs between FP32 and FP16.
    pub band_changes: usize,
}

/// Compare FP32 and FP16-stored scores over every unordered pair, with band edges `taus`.
#[must_use]
pub fn fp16_effect(vectors: &[Vec<f32>], taus: [f64; 3]) -> Fp16Effect {
    let quantised: Vec<Vec<f32>> = vectors.iter().map(|v| through_f16(v)).collect();
    let mut effect = Fp16Effect {
        pairs: 0,
        max_abs_diff: 0.0,
        band_changes: 0,
    };
    for i in 0..vectors.len() {
        for j in i + 1..vectors.len() {
            let (Some(exact), Some(stored)) = (
                cosine(&vectors[i], &vectors[j]),
                cosine(&quantised[i], &quantised[j]),
            ) else {
                continue;
            };
            effect.pairs += 1;
            effect.max_abs_diff = effect.max_abs_diff.max((exact - stored).abs());
            if band(exact, taus) != band(stored, taus) {
                effect.band_changes += 1;
            }
        }
    }
    effect
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn eer_of_a_hand_checked_fixture() {
        // same: 0.9 0.8 0.7 0.4 ; diff: 0.6 0.3 0.2 0.1
        // threshold 0.4: FAR = 1/4 (0.6), FRR = 1/4 (0.4) -> EER 0.25
        let same = [0.9, 0.8, 0.7, 0.4];
        let diff = [0.6, 0.3, 0.2, 0.1];
        let eer = equal_error_rate(&same, &diff).unwrap();
        assert!((eer.eer - 0.25).abs() < 1e-12, "{eer:?}");
        assert!((eer.threshold - 0.4).abs() < 1e-12, "{eer:?}");
    }

    #[test]
    fn perfectly_separable_scores_have_zero_eer() {
        let eer = equal_error_rate(&[0.9, 0.8], &[0.1, 0.2]).unwrap();
        assert!(eer.eer.abs() < 1e-12);
        assert!(equal_error_rate(&[], &[0.1]).is_none());
    }

    #[test]
    fn tau_at_far_never_exceeds_the_target_rate() {
        let diff: Vec<f64> = (0..1000).map(|i| f64::from(i) / 1000.0).collect();
        let same = [0.999, 0.5];
        let row = tau_at_far(&same, &diff, 0.01).unwrap();
        assert!(row.far <= 0.01, "{row:?}");
        assert!((row.tau - 0.989).abs() < 1e-9, "{row:?}");
        assert!((row.frr - 0.5).abs() < 1e-12);
    }

    #[test]
    fn pairs_split_into_same_cross_meeting_and_different_speaker() {
        let item = |s: &str, m: &str, v: [f32; 2]| Embedded {
            speaker: s.into(),
            meeting: m.into(),
            vector: v.to_vec(),
        };
        let items = [
            item("A", "m1", [1.0, 0.0]),
            item("A", "m2", [1.0, 0.0]),
            item("A", "m1", [0.0, 1.0]), // same meeting as the first A: not a cross-meeting pair
            item("B", "m1", [0.0, 1.0]),
        ];
        let scores = pair_scores(&items, 100);
        assert_eq!(scores.same.len(), 2); // (A m1, A m2) and (A m2, A m1-second)
        assert_eq!(scores.diff.len(), 3);
    }

    #[test]
    fn top2_finds_best_and_runner_up_per_row() {
        let scores = [0.1, 0.9, 0.5, 0.7, 0.2, 0.95];
        let rows = top2_per_row(&scores, 2, 3);
        assert_eq!(rows[0].best, (1, 0.9));
        assert_eq!(rows[0].second, (2, 0.5));
        assert_eq!(rows[1].best, (2, 0.95));
        assert_eq!(rows[1].second, (0, 0.7));
    }

    #[test]
    fn bands_follow_the_three_thresholds() {
        let taus = [0.5, 0.6, 0.7];
        assert_eq!(band(0.8, taus), Band::High);
        assert_eq!(band(0.65, taus), Band::Medium);
        assert_eq!(band(0.55, taus), Band::Low);
        assert_eq!(band(0.4, taus), Band::None);
    }

    #[test]
    fn fp16_storage_moves_scores_a_little_and_flips_a_band_at_the_edge() {
        let a = vec![0.6_f32, 0.8];
        let b = vec![0.8_f32, 0.6];
        let exact = cosine(&a, &b).unwrap(); // 0.96
        // FP16 rounds 0.6 up and 0.8 down, which lifts this pair's score by about 1e-4; a band
        // edge between the two scores makes the pair change band
        let taus = [exact + 5e-5, 2.0, 3.0];
        let effect = fp16_effect(&[a, b], taus);
        assert_eq!(effect.pairs, 1);
        assert!(
            effect.max_abs_diff > 0.0 && effect.max_abs_diff < 1e-3,
            "{effect:?}"
        );
        assert_eq!(effect.band_changes, 1, "{effect:?}");
    }
}
