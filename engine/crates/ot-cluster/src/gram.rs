//! The blocked CPU pair pass with an exact guard band.
//!
//! The unit rows are multiplied in blocks (`ndarray`'s `dot` runs `matrixmultiply`'s sgemm, the
//! pattern speakrs' own AHC uses for its Gram matrix), and each pair above the diagonal is
//! decided from its f32 similarity `s`:
//!
//! - `s >= cos + EPS`: joined outright;
//! - `s < cos - EPS`: never joined;
//! - otherwise the pair is recomputed as an f64 dot of the original rows and decided by
//!   `Cut::joins`.
//!
//! A 256-term f32 dot of unit vectors errs by about 1.5e-5 at worst (each product and each
//! partial sum rounds to 2^-24 relative), so `EPS = 1e-4` leaves the outright decisions beyond
//! doubt and the partition is the same for every block size.

use ndarray::ArrayView2;

use crate::ClusterError;
use crate::components::{Cut, PairSink, PairSource, PairStats};
use crate::normalise::Normalised;

/// Half-width of the guard band for an f32 block pass.
pub(crate) const BAND_F32: f64 = 1e-4;

/// Rows per block when the caller does not choose: a 1,024 x 1,024 f32 tile is 4 MB.
pub(crate) const DEFAULT_BLOCK: usize = 1024;

/// Blocked f32 Gram products on the CPU.
#[derive(Debug, Clone, Copy)]
pub struct BlockedGram {
    block: usize,
    band: f64,
}

impl BlockedGram {
    /// A pass with `block` rows per tile (at least 1) and the f32 guard band.
    #[must_use]
    pub fn new(block: usize) -> Self {
        Self {
            block: block.max(1),
            band: BAND_F32,
        }
    }

    /// A pass whose guard band is `band` wide; only the tests narrow it, to show it is needed.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn with_band(block: usize, band: f64) -> Self {
        Self {
            block: block.max(1),
            band,
        }
    }
}

impl Default for BlockedGram {
    fn default() -> Self {
        Self::new(DEFAULT_BLOCK)
    }
}

fn tile(
    unit: &[f32],
    dim: usize,
    from: usize,
    to: usize,
) -> Result<ArrayView2<'_, f32>, ClusterError> {
    ArrayView2::from_shape((to - from, dim), &unit[from * dim..to * dim])
        .map_err(|_| ClusterError::Internal("a tile does not fit its rows"))
}

impl PairSource for BlockedGram {
    fn edges(
        &mut self,
        rows: &Normalised<'_>,
        cut: Cut,
        sink: &mut impl PairSink,
    ) -> Result<PairStats, ClusterError> {
        let (n, dim) = (rows.len(), rows.dim());
        let cosine = cut.cosine();
        let (accept, reject) = (cosine + self.band, cosine - self.band);
        let mut stats = PairStats::default();
        for i0 in (0..n).step_by(self.block) {
            let i1 = (i0 + self.block).min(n);
            let left = tile(rows.unit(), dim, i0, i1)?;
            for j0 in (i0..n).step_by(self.block) {
                let j1 = (j0 + self.block).min(n);
                let right = tile(rows.unit(), dim, j0, j1)?;
                let sims = left.dot(&right.t());
                for ((r, c), &s) in sims.indexed_iter() {
                    let (i, j) = (i0 + r, j0 + c);
                    if j <= i {
                        continue;
                    }
                    let s = f64::from(s);
                    if s >= accept {
                        sink.edge(i, j);
                    } else if s >= reject {
                        stats.band_pairs += 1;
                        if cut.joins(rows.exact_dot(i, j)) {
                            sink.edge(i, j);
                        }
                    }
                }
            }
        }
        Ok(stats)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::components::Components;

    /// Rows `[1, x, 0 ..]` whose pairwise cosine is spread across the cut.
    fn rows(n: usize, dim: usize) -> Vec<f32> {
        (0..n)
            .flat_map(|i| {
                (0..dim).map(move |k| {
                    let phase = (i * 31 + k * 17) % 23;
                    (phase as f32 - 11.0) / 7.0 + if k == 0 { 3.0 } else { 0.0 }
                })
            })
            .collect()
    }

    fn edges_of(source: &mut BlockedGram, rows: &Normalised<'_>, cut: Cut) -> Vec<(usize, usize)> {
        struct Collect(Vec<(usize, usize)>);
        impl PairSink for Collect {
            fn edge(&mut self, i: usize, j: usize) {
                self.0.push((i, j));
            }
        }
        let mut sink = Collect(Vec::new());
        source.edges(rows, cut, &mut sink).unwrap();
        sink.0.sort_unstable();
        sink.0
    }

    fn brute(rows: &Normalised<'_>, cut: Cut) -> Vec<(usize, usize)> {
        let mut out = Vec::new();
        for i in 0..rows.len() {
            for j in i + 1..rows.len() {
                if cut.joins(rows.exact_dot(i, j)) {
                    out.push((i, j));
                }
            }
        }
        out
    }

    #[test]
    fn edges_equal_the_exact_pairs_for_every_block_size() {
        let (n, dim) = (70, 24);
        let raw = rows(n, dim);
        let order: Vec<usize> = (0..n).collect();
        let (norm, _) = Normalised::new(&raw, dim, &order);
        for threshold in [0.3, 0.5, 0.75] {
            let cut = Cut::new(threshold);
            let exact = brute(&norm, cut);
            assert!(!exact.is_empty() && exact.len() < n * (n - 1) / 2);
            for block in [1, 7, 64, n, 1024] {
                assert_eq!(
                    edges_of(&mut BlockedGram::new(block), &norm, cut),
                    exact,
                    "block {block}, threshold {threshold}"
                );
            }
        }
    }

    /// Pairs `(2p, 2p + 1)` of 256-d vectors built to sit at cosine 0.75 - 3e-8 in f64, then
    /// rounded to f32. 0.75 - 3e-8 is where an f32 similarity rounds from 0.75 down to the next
    /// float, so the pairs fall on both sides of the cut by about the size of an f32 dot's error.
    fn straddling_pairs(pairs: usize) -> Vec<f32> {
        let dim = 256;
        let mut state = 0x9E37_79B9_7F4A_7C15_u64;
        let mut next = move || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            (state >> 11) as f64 / (1_u64 << 53) as f64 * 2.0 - 1.0
        };
        let unit = |v: &mut Vec<f64>| {
            let n = v.iter().map(|x| x * x).sum::<f64>().sqrt();
            v.iter_mut().for_each(|x| *x /= n);
        };
        let mut out = Vec::with_capacity(pairs * 2 * dim);
        for _ in 0..pairs {
            let mut a: Vec<f64> = (0..dim).map(|_| next()).collect();
            let mut c: Vec<f64> = (0..dim).map(|_| next()).collect();
            unit(&mut a);
            let along: f64 = a.iter().zip(&c).map(|(x, y)| x * y).sum();
            c.iter_mut().zip(&a).for_each(|(y, x)| *y -= along * x);
            unit(&mut c);
            let cosine = 0.75_f64 - 3e-8;
            let side = (1.0_f64 - cosine * cosine).sqrt();
            out.extend(a.iter().map(|&x| x as f32));
            out.extend(
                a.iter()
                    .zip(&c)
                    .map(|(x, y)| (cosine * x + side * y) as f32),
            );
        }
        out
    }

    #[test]
    fn a_pair_on_the_wrong_side_in_f32_is_decided_by_the_f64_recheck() {
        let (pairs, dim) = (400, 256);
        let raw = straddling_pairs(pairs);
        let order: Vec<usize> = (0..2 * pairs).collect();
        let (norm, _) = Normalised::new(&raw, dim, &order);
        let cut = Cut::new(0.75);
        let exact: Vec<(usize, usize)> = (0..pairs)
            .map(|p| (2 * p, 2 * p + 1))
            .filter(|&(i, j)| cut.joins(norm.exact_dot(i, j)))
            .collect();
        assert!(
            !exact.is_empty() && exact.len() < pairs,
            "the fixture must straddle the cut, {} of {pairs} join",
            exact.len()
        );
        let only_partners = |edges: Vec<(usize, usize)>| -> Vec<(usize, usize)> {
            edges
                .into_iter()
                .filter(|&(i, j)| i % 2 == 0 && j == i + 1)
                .collect()
        };
        assert_eq!(
            only_partners(edges_of(&mut BlockedGram::default(), &norm, cut)),
            exact
        );
        assert_ne!(
            only_partners(edges_of(&mut BlockedGram::with_band(1024, 0.0), &norm, cut)),
            exact,
            "with no band the f32 pass decides some pair wrongly"
        );
    }

    #[test]
    fn band_pairs_are_counted() {
        let raw = [1.0_f32, 0.0, 0.75, 0.661_437_8, 0.0, 1.0];
        let (norm, _) = Normalised::new(&raw, 2, &[0, 1, 2]);
        let mut sink = Components::new(3);
        let stats = BlockedGram::default()
            .edges(&norm, Cut::new(0.75), &mut sink)
            .unwrap();
        assert_eq!(stats.band_pairs, 1);
    }
}
