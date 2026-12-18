//! Host reference of `nattn_flash_relbias_h64`: MPNet's self-attention with its relative
//! position bias (transformers 5.10.4 `models/mpnet/modeling_mpnet.py`).
//!
//! `MPNetEncoder.compute_position_bias` buckets `key - query` for every pair (positions are the
//! plain `0..seq`, padding included) with `relative_position_bucket` (32 buckets, maximum
//! distance 128), looks each bucket up in the `[32, heads]` embedding `relative_attention_bias`,
//! and `MPNetSelfAttention` adds it to the scaled scores before the key mask. The kernel takes
//! that embedding transposed, `[heads][32]` in FP32, and buckets in-kernel.

use super::attn::{LenAttention, masked_with_bias};

/// Buckets of MPNet's relative attention bias (`relative_attention_num_buckets`).
pub const BUCKETS: usize = 32;

/// Distance from which every pair shares the last bucket of its direction (`max_distance`).
pub(crate) const MAX_DISTANCE: usize = 128;

/// MPNet's bucket of `key` seen from `query`: `relative_position_bucket(key - query)` with 32
/// buckets and maximum distance 128.
///
/// With `n = query - key`: keys after the query take the upper 16 buckets; distances below 8
/// are their own bucket; from 8 on, the bucket is `8 + ⌊log(n / 8) / log(16) · 8⌋` capped at
/// 15. Since `log(16) / 8 = log(2) / 2`, that is `8 + ⌊log2(n² / 64)⌋ = 2 + ⌊log2(n²)⌋`, an
/// integer the kernel gets from a leading-zero count instead of a float `log` whose rounding at
/// the bucket edges could differ from PyTorch's. `tests/kernel_refs` checks it against
/// `relative_position_bucket` itself for every distance up to 600.
#[must_use]
pub fn bucket(query: usize, key: usize) -> usize {
    let half = BUCKETS / 2;
    let (base, n) = if key > query {
        (half, key - query)
    } else {
        (0, query - key)
    };
    let exact = half / 2;
    if n < exact {
        return base + n;
    }
    // From MAX_DISTANCE on the bucket is the last one; the cap also bounds `n²`.
    let n = n.min(MAX_DISTANCE);
    let log2_squared = (usize::BITS - 1 - (n * n).leading_zeros()) as usize;
    base + (2 + log2_squared).min(half - 1)
}

/// MPNet's attention over `qkv` (`[batch · seq, 3d]`) with the bias `table` (`[heads][32]`,
/// the transposed `relative_attention_bias.weight`): `masked_with_bias` with
/// `table[head][bucket(query, key)]`.
///
/// # Panics
///
/// When `table` holds fewer than `heads · 32` values.
#[must_use]
pub fn attention(qkv: &[f32], lens: &[u32], table: &[f32], shape: LenAttention) -> Vec<f32> {
    let heads = shape.d / shape.head_dim;
    assert!(
        table.len() >= heads * BUCKETS,
        "the bias table holds {} values, not {heads} x {BUCKETS}",
        table.len()
    );
    masked_with_bias(qkv, lens, shape, |head, query, key| {
        f64::from(table[head * BUCKETS + bucket(query, key)])
    })
}

#[cfg(test)]
mod tests {
    use super::bucket;

    #[test]
    fn buckets_follow_the_t5_layout() {
        // Same position and keys before the query: the lower half, from bucket 0.
        assert_eq!(bucket(5, 5), 0);
        assert_eq!(bucket(9, 2), 7);
        // Keys after the query: the upper half.
        assert_eq!(bucket(2, 3), 17);
        assert_eq!(bucket(0, 7), 23);
        // Logarithmic from distance 8: 8 + floor(2 log2(n / 8)).
        assert_eq!(bucket(8, 0), 8);
        assert_eq!(bucket(16, 0), 10);
        assert_eq!(bucket(0, 64), 16 + 14);
        // Capped at the last bucket of each direction.
        assert_eq!(bucket(91, 0), 15);
        assert_eq!(bucket(5000, 0), 15);
        assert_eq!(bucket(0, 5000), 31);
    }
}
