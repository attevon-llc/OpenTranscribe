// SPDX-License-Identifier: Apache-2.0
//! The counter-based draws of `wsearch_sample`: Philox4x32-10 (Salmon et al., "Parallel random
//! numbers: as easy as 1, 2, 3", SC 2011; Random123 `philox.h`) keyed on `(seed, window, row,
//! step)`, so a row's draws never depend on which rows share its batch
//! (row 23 of the kernel inventory).
//!
//! The counter, key and word layout, the uniform's `(2m + 1) / 2^24` mapping and the Gumbel
//! transform are those of `ot_whisper::reference::search::sample`, the host reference; a host
//! test feeds both the same keys.

/// Philox multipliers and Weyl constants (Salmon et al. 2011, table 2).
const M0: u32 = 0xD251_1F53;
const M1: u32 = 0xCD9E_8D57;
const W0: u32 = 0x9E37_79B9;
const W1: u32 = 0xBB67_AE85;

/// Philox4x32 with 10 rounds: four random words for a 128-bit counter and a 64-bit key.
#[inline(always)]
pub fn philox4x32_10(counter: [u32; 4], key: [u32; 2]) -> [u32; 4] {
    let (mut c, mut k) = (counter, key);
    let mut round = 0;
    while round < 10 {
        if round > 0 {
            k = [k[0].wrapping_add(W0), k[1].wrapping_add(W1)];
        }
        let p0 = M0 as u64 * c[0] as u64;
        let p1 = M1 as u64 * c[2] as u64;
        let (hi0, lo0) = ((p0 >> 32) as u32, p0 as u32);
        let (hi1, lo1) = ((p1 >> 32) as u32, p1 as u32);
        c = [hi1 ^ c[1] ^ k[0], lo1, hi0 ^ c[3] ^ k[1], lo0];
        round += 1;
    }
    c
}

/// What identifies the draws of one row: the request seed, the window and the row's place in
/// its group (the `best_of` replica).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DrawKey {
    /// Seed, low word.
    pub seed_lo: u32,
    /// Seed, high word.
    pub seed_hi: u32,
    /// Window index within the request.
    pub window: u32,
    /// Row within the group.
    pub row: u32,
}

impl DrawKey {
    /// The four words of the counter block holding vocabulary entries `4 · block .. 4 · block + 4`
    /// at `step`.
    #[inline(always)]
    pub fn words(&self, step: u32, block: u32) -> [u32; 4] {
        philox4x32_10(
            [block, step, self.row, self.window],
            [self.seed_lo, self.seed_hi],
        )
    }
}

/// A Philox word as a uniform in (0, 1): the top 23 bits as `(2m + 1) / 2^24`, exact in `f32`.
#[inline(always)]
pub fn uniform(word: u32) -> f32 {
    (2 * (word >> 9) + 1) as f32 * (1.0 / 16_777_216.0)
}

/// The Gumbel noise of a uniform, `-ln(-ln u)`, in the reference's expression.
#[inline(always)]
pub fn gumbel(u: f32) -> f32 {
    -(-u.ln()).ln()
}

/// The value Gumbel-max compares for one entry: the log probability times the rounded inverse
/// temperature, rounded as the arithmetic stores it, plus the noise (CTranslate2
/// `src/sampling.cc:68-73` for the tempering).
#[inline(always)]
pub fn tempered(
    log_prob: f32,
    inverse_temperature: f32,
    noise: f32,
    round: impl Fn(f32) -> f32,
) -> f32 {
    round(log_prob * inverse_temperature) + noise
}
