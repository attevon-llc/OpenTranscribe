//! A seeded Poisson arrival generator for the dynamic-batching sweeps (S14).
//!
//! Self-contained on purpose: a stable stream for a given seed matters more than the RNG
//! family, and external RNG crates change their streams between versions.

/// SplitMix64: a tiny deterministic generator with a fixed, documented stream.
#[derive(Debug, Clone)]
pub struct SplitMix64(u64);

impl SplitMix64 {
    /// Creates a generator from `seed`.
    #[must_use]
    pub fn new(seed: u64) -> Self {
        Self(seed)
    }

    /// Next 64 random bits.
    pub fn next_u64(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }

    /// Uniform in the open interval (0, 1).
    pub fn next_open_unit(&mut self) -> f64 {
        ((self.next_u64() >> 11) as f64 + 0.5) / (1u64 << 53) as f64
    }
}

/// Arrival times, in seconds from zero, of a Poisson process with `rate_per_s` events per second
/// over `duration_s`.
///
/// # Panics
/// Never; a non-positive or non-finite rate yields no arrivals.
#[must_use]
pub fn arrivals(rate_per_s: f64, duration_s: f64, seed: u64) -> Vec<f64> {
    if !(rate_per_s.is_finite() && rate_per_s > 0.0) {
        return Vec::new();
    }
    let mut rng = SplitMix64::new(seed);
    let mut t = 0.0;
    let mut out = Vec::new();
    loop {
        t += -rng.next_open_unit().ln() / rate_per_s;
        if t >= duration_s {
            return out;
        }
        out.push(t);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn same_seed_same_stream() {
        assert_eq!(arrivals(50.0, 5.0, 7), arrivals(50.0, 5.0, 7));
        assert_ne!(arrivals(50.0, 5.0, 7), arrivals(50.0, 5.0, 8));
    }

    #[test]
    fn arrivals_are_sorted_and_in_range() {
        let a = arrivals(20.0, 10.0, 1);
        assert!(a.windows(2).all(|w| w[0] < w[1]));
        assert!(a.iter().all(|t| (0.0..10.0).contains(t)));
    }

    #[test]
    fn mean_rate_is_close_to_requested() {
        let n = arrivals(100.0, 200.0, 42).len() as f64;
        assert!((n / 200.0 - 100.0).abs() < 3.0, "observed {}", n / 200.0);
    }

    #[test]
    fn degenerate_rates_give_nothing() {
        assert!(arrivals(0.0, 10.0, 1).is_empty());
        assert!(arrivals(f64::NAN, 10.0, 1).is_empty());
    }
}
