//! The sampling choice: Gumbel-max over tempered log probabilities, with a counter-based
//! generator so a device kernel can reproduce every draw.
//!
//! CTranslate2 samples with a process-global generator (`RandomSampler`,
//! `src/sampling.cc:36-101`), so its draws cannot be reproduced and only the distribution is
//! ported: the scores are the log-softmax **divided by the temperature**, the choice is drawn
//! from their softmax, and the score **kept** for the hypothesis is the untempered log
//! probability (`:100`). This module draws with Philox4x32-10 (Salmon et al., "Parallel random
//! numbers: as easy as 1, 2, 3", SC 2011) keyed on `(seed, window, row, step)`, so the draw of a
//! row never depends on which other rows share its batch (plan section 2.4, entry 23).

/// Philox multipliers and Weyl constants (Salmon et al. 2011, table 2; Random123 `philox.h`).
const M0: u32 = 0xD251_1F53;
const M1: u32 = 0xCD9E_8D57;
const W0: u32 = 0x9E37_79B9;
const W1: u32 = 0xBB67_AE85;

/// Philox4x32 with 10 rounds: four random words for a 128-bit counter and a 64-bit key.
#[must_use]
pub fn philox4x32_10(counter: [u32; 4], key: [u32; 2]) -> [u32; 4] {
    let (mut c, mut k) = (counter, key);
    for round in 0..10 {
        if round > 0 {
            k = [k[0].wrapping_add(W0), k[1].wrapping_add(W1)];
        }
        let p0 = u64::from(M0) * u64::from(c[0]);
        let p1 = u64::from(M1) * u64::from(c[2]);
        let (hi0, lo0) = split(p0);
        let (hi1, lo1) = split(p1);
        c = [hi1 ^ c[1] ^ k[0], lo1, hi0 ^ c[3] ^ k[1], lo0];
    }
    c
}

fn split(product: u64) -> (u32, u32) {
    let [h0, h1, h2, h3, l0, l1, l2, l3] = product.to_be_bytes();
    (
        u32::from_be_bytes([h0, h1, h2, h3]),
        u32::from_be_bytes([l0, l1, l2, l3]),
    )
}

/// What identifies the draws of one decoding row.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SampleKey {
    /// Request seed.
    pub seed: u64,
    /// Window index within the request.
    pub window: u32,
    /// Row within the window's group (the `best_of` replica).
    pub row: u32,
}

impl SampleKey {
    /// The uniform draw in (0, 1) for vocabulary entry `index` at `step`.
    ///
    /// Counter `[index / 4, step, row, window]`, key `[seed low, seed high]`, word `index % 4`;
    /// the top 23 bits become `(2m + 1) / 2^24`, which is exact in `f32` and never 0 or 1.
    #[must_use]
    pub fn uniform(&self, step: u32, index: u32) -> f32 {
        let [s0, s1, s2, s3, s4, s5, s6, s7] = self.seed.to_le_bytes();
        let key = [
            u32::from_le_bytes([s0, s1, s2, s3]),
            u32::from_le_bytes([s4, s5, s6, s7]),
        ];
        let words = philox4x32_10([index / 4, step, self.row, self.window], key);
        let word = words[(index % 4) as usize];
        #[expect(clippy::cast_precision_loss, reason = "2m + 1 < 2^24 is exact in f32")]
        let odd = (2 * (word >> 9) + 1) as f32;
        odd * (1.0 / 16_777_216.0)
    }
}

/// The Gumbel-max choice over `log_probs / temperature`, ties to the lower id.
///
/// The tempered value is computed as upstream computes it: the log probability times
/// `1 / temperature`, both in the arithmetic's type (`src/sampling.cc:68-73`).
#[must_use]
pub fn gumbel_choice(
    log_probs: &[f32],
    temperature: f32,
    key: SampleKey,
    step: u32,
    round: impl Fn(f32) -> f32,
) -> u32 {
    let inverse = round(1.0 / temperature);
    let mut best = (0u32, f32::NEG_INFINITY);
    for (index, lp) in (0u32..).zip(log_probs) {
        let u = key.uniform(step, index);
        let gumbel = -(-u.ln()).ln();
        let value = round(lp * inverse) + gumbel;
        if value > best.1 {
            best = (index, value);
        }
    }
    best.0
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Known-answer vectors of Random123's `kat_vectors` for philox4x32_10.
    #[test]
    fn philox_matches_the_random123_known_answers() {
        assert_eq!(
            philox4x32_10([0, 0, 0, 0], [0, 0]),
            [0x6627_e8d5, 0xe169_c58d, 0xbc57_ac4c, 0x9b00_dbd8]
        );
        assert_eq!(
            philox4x32_10([u32::MAX; 4], [u32::MAX; 2]),
            [0x408f_276d, 0x41c8_3b0e, 0xa20b_c7c6, 0x6d54_51fd]
        );
        assert_eq!(
            philox4x32_10(
                [0x243f_6a88, 0x85a3_08d3, 0x1319_8a2e, 0x0370_7344],
                [0xa409_3822, 0x299f_31d0]
            ),
            [0xd16c_fe09, 0x94fd_cceb, 0x5001_e420, 0x2412_6ea1]
        );
    }

    #[test]
    fn draws_are_reproducible_and_change_with_every_key_part() {
        let key = SampleKey {
            seed: 42,
            window: 3,
            row: 1,
        };
        let u = key.uniform(7, 100);
        assert_eq!(u, key.uniform(7, 100));
        assert!(u > 0.0 && u < 1.0);
        assert_ne!(u, key.uniform(8, 100));
        assert_ne!(u, key.uniform(7, 101));
        assert_ne!(u, SampleKey { row: 2, ..key }.uniform(7, 100));
        assert_ne!(u, SampleKey { window: 4, ..key }.uniform(7, 100));
        assert_ne!(u, SampleKey { seed: 43, ..key }.uniform(7, 100));
    }

    #[test]
    fn gumbel_max_follows_the_tempered_distribution() {
        // p = (0.7, 0.2, 0.1): at temperature 1 the empirical shares match within 2%.
        let log_probs: Vec<f32> = [0.7f32, 0.2, 0.1].iter().map(|p| p.ln()).collect();
        let mut counts = [0usize; 3];
        for window in 0..20_000u32 {
            let key = SampleKey {
                seed: 9,
                window,
                row: 0,
            };
            counts[gumbel_choice(&log_probs, 1.0, key, 0, |x| x) as usize] += 1;
        }
        let shares: Vec<f64> = counts.iter().map(|c| *c as f64 / 20_000.0).collect();
        for (share, want) in shares.iter().zip([0.7, 0.2, 0.1]) {
            assert!((share - want).abs() < 0.02, "{shares:?}");
        }
    }

    #[test]
    fn a_low_temperature_picks_the_argmax() {
        let log_probs = [-3.0f32, -0.1, -2.5];
        for window in 0..100u32 {
            let key = SampleKey {
                seed: 1,
                window,
                row: 0,
            };
            assert_eq!(gumbel_choice(&log_probs, 0.01, key, 0, |x| x), 1);
        }
    }
}
