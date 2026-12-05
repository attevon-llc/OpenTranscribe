//! Small numeric helpers shared by the spikes.

/// Linear-interpolated percentile (`p` in `[0, 100]`) of `values`; `None` when empty.
/// NaN values are ignored.
#[must_use]
pub fn percentile(values: &[f64], p: f64) -> Option<f64> {
    let mut sorted: Vec<f64> = values.iter().copied().filter(|v| !v.is_nan()).collect();
    if sorted.is_empty() {
        return None;
    }
    sorted.sort_by(f64::total_cmp);
    let rank = p.clamp(0.0, 100.0) / 100.0 * (sorted.len() - 1) as f64;
    let low = rank.floor() as usize;
    let high = rank.ceil() as usize;
    let fraction = rank - low as f64;
    Some(sorted[low] + (sorted[high] - sorted[low]) * fraction)
}

/// Distribution summary used in every spike's JSON.
#[derive(Debug, Clone, PartialEq, serde::Serialize)]
pub struct Summary {
    /// Number of values.
    pub n: usize,
    /// Minimum.
    pub min: f64,
    /// 1st percentile.
    pub p1: f64,
    /// Median.
    pub p50: f64,
    /// 95th percentile.
    pub p95: f64,
    /// Maximum.
    pub max: f64,
    /// Arithmetic mean.
    pub mean: f64,
}

impl Summary {
    /// Summarise `values`; `None` when there are none.
    #[must_use]
    pub fn of(values: &[f64]) -> Option<Self> {
        let finite: Vec<f64> = values.iter().copied().filter(|v| !v.is_nan()).collect();
        let n = finite.len();
        Some(Self {
            n,
            min: percentile(&finite, 0.0)?,
            p1: percentile(&finite, 1.0)?,
            p50: percentile(&finite, 50.0)?,
            p95: percentile(&finite, 95.0)?,
            max: percentile(&finite, 100.0)?,
            mean: finite.iter().sum::<f64>() / n as f64,
        })
    }
}

/// Cosine similarity of two equal-length vectors, accumulated in `f64`.
/// `None` when the lengths differ or either vector has no length.
#[must_use]
pub fn cosine(a: &[f32], b: &[f32]) -> Option<f64> {
    if a.len() != b.len() {
        return None;
    }
    let (mut dot, mut na, mut nb) = (0.0_f64, 0.0_f64, 0.0_f64);
    for (&x, &y) in a.iter().zip(b) {
        let (x, y) = (f64::from(x), f64::from(y));
        dot += x * y;
        na += x * x;
        nb += y * y;
    }
    let denom = (na * nb).sqrt();
    (denom > 0.0).then(|| dot / denom)
}

/// Mean cosine over all unordered pairs; `None` below two vectors or when a pair has no cosine.
#[must_use]
pub fn mean_pairwise_cosine(vectors: &[Vec<f32>]) -> Option<f64> {
    let mut total = 0.0;
    let mut pairs = 0_u32;
    for (i, a) in vectors.iter().enumerate() {
        for b in &vectors[i + 1..] {
            total += cosine(a, b)?;
            pairs += 1;
        }
    }
    (pairs > 0).then(|| total / f64::from(pairs))
}

/// L2-normalise in place; returns `false` (leaving the vector untouched) for a zero vector.
pub fn l2_normalise(vector: &mut [f32]) -> bool {
    let norm = vector
        .iter()
        .map(|v| f64::from(*v).powi(2))
        .sum::<f64>()
        .sqrt();
    if norm <= 0.0 {
        return false;
    }
    for value in vector.iter_mut() {
        *value = (f64::from(*value) / norm) as f32;
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn percentile_interpolates_between_ranks() {
        let values = [4.0, 1.0, 3.0, 2.0];
        assert_eq!(percentile(&values, 0.0), Some(1.0));
        assert_eq!(percentile(&values, 50.0), Some(2.5));
        assert_eq!(percentile(&values, 100.0), Some(4.0));
        assert_eq!(percentile(&[], 50.0), None);
    }

    #[test]
    fn cosine_of_known_vectors() {
        assert!((cosine(&[1.0, 0.0], &[1.0, 0.0]).unwrap() - 1.0).abs() < 1e-12);
        assert!(cosine(&[1.0, 0.0], &[0.0, 1.0]).unwrap().abs() < 1e-12);
        assert_eq!(cosine(&[1.0], &[1.0, 2.0]), None);
        assert_eq!(cosine(&[0.0, 0.0], &[1.0, 0.0]), None);
    }

    #[test]
    fn mean_pairwise_cosine_averages_every_pair() {
        let vectors = [vec![1.0, 0.0], vec![1.0, 0.0], vec![0.0, 1.0]];
        // pairs: (0,1)=1, (0,2)=0, (1,2)=0
        assert!((mean_pairwise_cosine(&vectors).unwrap() - 1.0 / 3.0).abs() < 1e-12);
        assert_eq!(mean_pairwise_cosine(&vectors[..1]), None);
    }

    #[test]
    fn normalise_gives_unit_length() {
        let mut v = [3.0_f32, 4.0];
        assert!(l2_normalise(&mut v));
        assert!((f64::from(v[0]) - 0.6).abs() < 1e-6);
        assert!(!l2_normalise(&mut [0.0, 0.0]));
    }
}
