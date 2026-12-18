//! Embedding windows: how a span is cut to the model's window, how a request's windows are
//! pooled into one vector, and the quality figure that goes with it.
//!
//! The window rule is a port of `fit_to_window` in
//! `v0.6.1:backend/app/services/native_embedding_client.py` (issue #571, whose tests are ported to
//! `tests/embed_rule.rs`): a clip shorter than the model window is **repeated** to fill it,
//! never zero-padded, because padding pools silence at full mask weight.

use crate::types::{EMBEDDING_DIM, Vector};

/// The samples in one embedding window: 10 s at 16 kHz.
pub const WINDOW_SAMPLES: usize = 160_000;

/// Most windows one span is tiled into; beyond it the windows are spread evenly across the span
/// (a sample of the whole span, never a truncation of its head).
pub const MAX_TILES: usize = 60;

/// How an embedding span is cut to windows (config `embed.window_rule`, M0 row S4b).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WindowRule {
    /// Fit the span to whole 10 s windows (today's #571 rule).
    TileTo10s,
    /// Hand the span to the model as it is.
    NativeLength,
}

/// How one window is made from a span of `len` samples.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WindowPlan {
    /// The span's samples from `offset` for `len` samples.
    Slice {
        /// First sample, relative to the span.
        offset: usize,
        /// Number of samples.
        len: usize,
    },
    /// The whole span repeated until it fills the model window.
    Repeat,
}

/// The windows `rule` cuts a span of `span_len` samples into; none for an empty span. Planning
/// copies nothing, so a caller can build the windows a few at a time ([`WindowPlan::cut`]).
#[must_use]
pub fn plan_windows(span_len: usize, rule: WindowRule) -> Vec<WindowPlan> {
    if span_len == 0 {
        return Vec::new();
    }
    match rule {
        WindowRule::NativeLength => vec![WindowPlan::Slice {
            offset: 0,
            len: span_len,
        }],
        WindowRule::TileTo10s if span_len < WINDOW_SAMPLES => vec![WindowPlan::Repeat],
        WindowRule::TileTo10s => {
            let count = (span_len / WINDOW_SAMPLES).clamp(1, MAX_TILES);
            even_starts(span_len - WINDOW_SAMPLES, count)
                .map(|offset| WindowPlan::Slice {
                    offset,
                    len: WINDOW_SAMPLES,
                })
                .collect()
        }
    }
}

impl WindowPlan {
    /// The window's samples, cut from `span` (the span the plan was made for).
    #[must_use]
    pub fn cut(self, span: &[f32]) -> Vec<f32> {
        match self {
            Self::Slice { offset, len } => span[offset..offset + len].to_vec(),
            Self::Repeat => span.iter().copied().cycle().take(WINDOW_SAMPLES).collect(),
        }
    }
}

/// Cuts `samples` into the windows `rule` asks for. Empty input gives no window.
#[must_use]
pub fn fit_to_window(samples: &[f32], rule: WindowRule) -> Vec<Vec<f32>> {
    plan_windows(samples.len(), rule)
        .into_iter()
        .map(|plan| plan.cut(samples))
        .collect()
}

/// `np.linspace(0, last, count).astype(int)`: the same float arithmetic (step times index, the
/// final point set exactly), so the starts match the Python rule to the sample.
fn even_starts(last: usize, count: usize) -> impl Iterator<Item = usize> {
    let last_f = last as f64;
    let step = if count > 1 {
        last_f / (count - 1) as f64
    } else {
        0.0
    };
    (0..count).map(move |i| {
        if i + 1 == count && count > 1 {
            last
        } else {
            (i as f64 * step) as usize
        }
    })
}

/// A vector's length.
fn norm(v: &[f32]) -> f64 {
    v.iter()
        .map(|x| f64::from(*x) * f64::from(*x))
        .sum::<f64>()
        .sqrt()
}

/// `v / |v|`, or `None` for a zero or non-finite vector (it has no direction).
#[must_use]
pub(crate) fn normalised(v: &Vector) -> Option<Vector> {
    let n = norm(v);
    if !n.is_finite() || n <= 0.0 {
        return None;
    }
    let mut out = [0.0_f32; EMBEDDING_DIM];
    for (o, x) in out.iter_mut().zip(v) {
        *o = (f64::from(*x) / n) as f32;
    }
    Some(out)
}

/// One item's embedding: the pooled vector and how well its windows agree.
#[derive(Debug, Clone, PartialEq)]
pub struct Pooled {
    /// The mean of the L2-normalised window vectors, L2-normalised.
    pub vector: Vector,
    /// Mean pairwise cosine of the window vectors; `None` for a single window.
    pub quality: Option<f32>,
    /// Windows that contributed.
    pub windows_used: u32,
}

/// Pools window vectors into one: mean of the L2-normalised vectors, then normalised. Zero
/// vectors are dropped. `None` when no vector has a direction or the mean cancels out.
#[must_use]
pub fn pool(vectors: &[Vector]) -> Option<Pooled> {
    let unit: Vec<Vector> = vectors.iter().filter_map(normalised).collect();
    if unit.is_empty() {
        return None;
    }
    let mut mean = [0.0_f64; EMBEDDING_DIM];
    for v in &unit {
        for (m, x) in mean.iter_mut().zip(v) {
            *m += f64::from(*x);
        }
    }
    let mut pooled = [0.0_f32; EMBEDDING_DIM];
    for (p, m) in pooled.iter_mut().zip(&mean) {
        *p = (*m / unit.len() as f64) as f32;
    }
    Some(Pooled {
        vector: normalised(&pooled)?,
        quality: mean_pairwise_cosine(&unit),
        windows_used: u32::try_from(unit.len()).unwrap_or(u32::MAX),
    })
}

/// Mean cosine over every pair of unit vectors; `None` below two vectors.
fn mean_pairwise_cosine(unit: &[Vector]) -> Option<f32> {
    if unit.len() < 2 {
        return None;
    }
    let mut sum = 0.0_f64;
    let mut pairs = 0_u32;
    for (i, a) in unit.iter().enumerate() {
        for b in &unit[i + 1..] {
            sum += a
                .iter()
                .zip(b)
                .map(|(x, y)| f64::from(*x) * f64::from(*y))
                .sum::<f64>();
            pairs += 1;
        }
    }
    Some((sum / f64::from(pairs)) as f32)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn axis(i: usize, scale: f32) -> Vector {
        let mut v = [0.0; EMBEDDING_DIM];
        v[i] = scale;
        v
    }

    #[test]
    fn a_single_vector_pools_to_itself_with_no_quality() {
        let p = pool(&[axis(3, 5.0)]).expect("pooled");
        assert_eq!(p.vector, axis(3, 1.0));
        assert_eq!(p.quality, None);
        assert_eq!(p.windows_used, 1);
    }

    #[test]
    fn two_orthogonal_vectors_have_zero_quality_and_a_diagonal_mean() {
        let p = pool(&[axis(0, 2.0), axis(1, 7.0)]).expect("pooled");
        assert!(p.quality.expect("two windows") < 1e-6);
        let expect = std::f32::consts::FRAC_1_SQRT_2;
        assert!((p.vector[0] - expect).abs() < 1e-6 && (p.vector[1] - expect).abs() < 1e-6);
        assert_eq!(p.windows_used, 2);
    }

    #[test]
    fn identical_vectors_have_quality_one() {
        let p = pool(&[axis(5, 1.0), axis(5, 4.0), axis(5, 0.5)]).expect("pooled");
        assert!((p.quality.expect("windows") - 1.0).abs() < 1e-6);
    }

    #[test]
    fn zero_vectors_are_dropped_and_opposites_cancel() {
        let p = pool(&[axis(0, 1.0), [0.0; EMBEDDING_DIM]]).expect("pooled");
        assert_eq!(p.windows_used, 1);
        assert_eq!(pool(&[axis(0, 1.0), axis(0, -1.0)]), None);
        assert_eq!(pool(&[]), None);
    }
}
