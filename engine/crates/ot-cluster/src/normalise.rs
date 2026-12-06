//! Row norms in f64, the f32 unit rows of the block pass and the exact dot of two rows.
//!
//! v0.7.0 normalises in f32 with a norm clamp of 1e-8, so a zero vector becomes a row of zeros
//! that is 1.0 away from everything. Here a zero or non-finite vector is dropped from the
//! similarity work and reported as a singleton: the same cluster for every threshold above 0.

/// The valid rows of a request, in the caller's chosen order.
#[derive(Debug)]
pub struct Normalised<'a> {
    dim: usize,
    raw: &'a [f32],
    /// Request row of each kept row.
    request_rows: Vec<usize>,
    norms: Vec<f64>,
    unit: Vec<f32>,
}

/// `Some(norm)` for a vector whose entries are all finite and whose norm is a positive finite
/// number, summed in f64.
fn norm(row: &[f32]) -> Option<f64> {
    let mut sum = 0.0_f64;
    for &x in row {
        if !x.is_finite() {
            return None;
        }
        let x = f64::from(x);
        sum += x * x;
    }
    let norm = sum.sqrt();
    (norm.is_finite() && norm > 0.0).then_some(norm)
}

impl<'a> Normalised<'a> {
    /// Keeps the rows of `raw` (row-major, `dim` floats each) named by `order` that are usable
    /// vectors, and returns them with the positions in `order` of the rows it dropped.
    #[must_use]
    pub fn new(raw: &'a [f32], dim: usize, order: &[usize]) -> (Self, Vec<usize>) {
        let mut request_rows = Vec::with_capacity(order.len());
        let mut norms = Vec::with_capacity(order.len());
        let mut unit = Vec::with_capacity(order.len() * dim);
        let mut dropped = Vec::new();
        for (position, &row) in order.iter().enumerate() {
            let values = &raw[row * dim..(row + 1) * dim];
            match norm(values) {
                Some(n) => {
                    request_rows.push(row);
                    norms.push(n);
                    unit.extend(values.iter().map(|&x| (f64::from(x) / n) as f32));
                }
                None => dropped.push(position),
            }
        }
        (
            Self {
                dim,
                raw,
                request_rows,
                norms,
                unit,
            },
            dropped,
        )
    }

    /// Number of kept rows.
    #[must_use]
    pub fn len(&self) -> usize {
        self.norms.len()
    }

    /// True when no row was usable.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.norms.is_empty()
    }

    /// The vector dimension.
    #[must_use]
    pub fn dim(&self) -> usize {
        self.dim
    }

    /// The unit rows of the kept rows, row-major, in f32.
    #[must_use]
    pub fn unit(&self) -> &[f32] {
        &self.unit
    }

    /// Request row of kept row `k`.
    #[must_use]
    pub fn request_row(&self, k: usize) -> usize {
        self.request_rows[k]
    }

    fn raw_row(&self, k: usize) -> &[f32] {
        let row = self.request_rows[k];
        &self.raw[row * self.dim..(row + 1) * self.dim]
    }

    /// Kept row `k` as an f64 unit vector.
    #[must_use]
    pub fn unit_f64(&self, k: usize) -> Vec<f64> {
        let n = self.norms[k];
        self.raw_row(k).iter().map(|&x| f64::from(x) / n).collect()
    }

    /// The cosine of kept rows `a` and `b`: the f32 products are exact in f64, summed in index
    /// order, divided by the product of the f64 norms. A pure function of the two rows, so every
    /// caller and every block layout gets the same number.
    #[must_use]
    pub fn exact_dot(&self, a: usize, b: usize) -> f64 {
        let dot: f64 = self
            .raw_row(a)
            .iter()
            .zip(self.raw_row(b))
            .map(|(&x, &y)| f64::from(x) * f64::from(y))
            .sum();
        (dot / (self.norms[a] * self.norms[b])).clamp(-1.0, 1.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn zero_and_non_finite_rows_are_dropped_and_positions_reported() {
        let raw = [
            1.0,
            0.0, // 0
            0.0,
            0.0, // 1: zero
            f32::NAN,
            1.0, // 2: NaN
            0.0,
            f32::INFINITY, // 3: inf
            3.0,
            4.0, // 4
        ];
        let (rows, dropped) = Normalised::new(&raw, 2, &[0, 1, 2, 3, 4]);
        assert_eq!(dropped, [1, 2, 3]);
        assert_eq!(rows.len(), 2);
        assert_eq!(rows.request_row(1), 4);
        assert_eq!(rows.unit(), [1.0, 0.0, 0.6, 0.8]);
    }

    #[test]
    fn exact_dot_is_symmetric_and_clamped() {
        let raw = [1.0, 2.0, 3.0, 2.0, 4.0, 6.0, -1.0, -2.0, -3.0];
        let (rows, _) = Normalised::new(&raw, 3, &[0, 1, 2]);
        assert_eq!(rows.exact_dot(0, 1), 1.0);
        assert_eq!(rows.exact_dot(0, 2), -1.0);
        assert_eq!(rows.exact_dot(1, 0), rows.exact_dot(0, 1));
    }

    #[test]
    fn order_selects_and_orders_rows() {
        let raw = [1.0, 0.0, 0.0, 1.0];
        let (rows, dropped) = Normalised::new(&raw, 2, &[1, 0]);
        assert!(dropped.is_empty());
        assert_eq!(rows.unit(), [0.0, 1.0, 1.0, 0.0]);
        assert_eq!(rows.request_row(0), 1);
    }
}
