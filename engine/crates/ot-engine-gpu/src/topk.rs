//! Top-k selection over the rows of a score matrix: the voiceprint matcher's last step.
//!
//! The contract, shared by the device kernels (`engine/kernels/ot-engine-kernels/src/topk.rs`)
//! and [`topk_reference`]: scores are row-major `[q, n]` f32 (one GEMM's output, `Q · Pᵀ`). Each
//! row's result is its `k` largest scores, ordered by score descending and ties by the lower
//! index. `-0.0` and `+0.0` are equal (a tie), and a returned score keeps the input's bits. A
//! NaN is never selected; a row with fewer than `k` selectable scores is padded with
//! `(u32::MAX, -inf)`.
//!
//! [`topk_reference`] is the oracle of every GPU parity test (M1 row E9); `TopK` (features
//! `kernels-*`) runs the kernels.

#[cfg(feature = "kernels-sm75")]
pub mod bench;
#[cfg(feature = "kernels-sm75")]
#[expect(
    unsafe_code,
    reason = "kernel launches and pinned allocation are driver FFI"
)]
mod device;

#[cfg(feature = "kernels-sm75")]
pub use device::TopK;

/// The kernel entry points of the `topk` area that the host looks up by name.
pub mod device_entries {
    /// Pass 1: each chunk's `k` best keys.
    pub const CHUNKS: &str = "topk_chunks";
    /// Pass 2: each row's final `k`.
    pub const MERGE: &str = "topk_merge";
}

/// The id of a padding slot.
pub const PAD_ID: u32 = u32::MAX;

/// The largest `k` `TopK` accepts: each rank costs the kernels one scan of their input.
pub const MAX_K: usize = 64;

/// The `k` best of each row.
#[derive(Debug, Clone, PartialEq)]
pub struct TopKResult {
    /// Row-major `[q, k]` column indices; [`PAD_ID`] in padding slots.
    pub ids: Vec<u32>,
    /// Row-major `[q, k]` scores, bit for bit the input's; `-inf` in padding slots.
    pub scores: Vec<f32>,
    /// Results per row.
    pub k: usize,
}

impl TopKResult {
    /// A result of `q` rows that are all padding.
    fn padding(q: usize, k: usize) -> Self {
        Self {
            ids: vec![PAD_ID; q * k],
            scores: vec![f32::NEG_INFINITY; q * k],
            k,
        }
    }
}

/// Why a top-k request is refused.
#[derive(Debug, thiserror::Error)]
pub enum TopKError {
    /// The score buffer is not `q × n`.
    #[error("scores hold {len} values, expected q × n = {q} × {n}")]
    Shape {
        /// Values given.
        len: usize,
        /// Rows.
        q: usize,
        /// Columns.
        n: usize,
    },
    /// A dimension is above what the selector was sized for or the kernels support.
    #[error("{what} is {value}, above the limit {limit}")]
    Limit {
        /// Which dimension.
        what: &'static str,
        /// The requested value.
        value: usize,
        /// The largest accepted value.
        limit: usize,
    },
    /// cudakit refused (no device, area not built, module load).
    #[cfg(feature = "kernels-sm75")]
    #[error("CUDA: {0}")]
    Cuda(#[from] cudakit::Error),
    /// The driver failed an allocation, copy or launch.
    #[cfg(feature = "kernels-sm75")]
    #[error("CUDA driver: {0}")]
    Driver(#[from] cudakit::cudarc::driver::DriverError),
}

/// Columns per row must leave `!index` non-zero, so the key of a real score is never the
/// empty key. `u32::MAX` is also the padding id.
pub const MAX_N: usize = u32::MAX as usize - 1;

/// Orders `(score, index)` as one `u64`, the kernels' key: larger key = higher score, then
/// lower index; 0 for NaN. See the kernel crate for the derivation.
fn sort_key(score: f32, index: u32) -> u64 {
    const SIGN: u32 = 0x8000_0000;
    if score.is_nan() {
        return 0;
    }
    let bits = if score == 0.0 { 0 } else { score.to_bits() };
    let ordered = if bits & SIGN != 0 { !bits } else { bits | SIGN };
    (u64::from(ordered) << 32) | u64::from(!index)
}

/// The host reference: the same contract as the kernels, in plain Rust.
///
/// Partial selection (`select_nth_unstable`) over the same keys the kernels use, then a sort
/// of the `k` winners; keys are unique, so the order is total and deterministic.
///
/// # Errors
///
/// [`TopKError::Shape`] when `scores.len() != q * n`; [`TopKError::Limit`] when `n` exceeds
/// [`MAX_N`].
pub fn topk_reference(
    scores: &[f32],
    q: usize,
    n: usize,
    k: usize,
) -> Result<TopKResult, TopKError> {
    if q.checked_mul(n) != Some(scores.len()) {
        return Err(TopKError::Shape {
            len: scores.len(),
            q,
            n,
        });
    }
    if n > MAX_N {
        return Err(TopKError::Limit {
            what: "n",
            value: n,
            limit: MAX_N,
        });
    }
    let mut result = TopKResult::padding(q, k);
    if n == 0 || k == 0 {
        return Ok(result);
    }
    for (row, values) in scores.chunks_exact(n).enumerate() {
        let mut keys: Vec<u64> = values
            .iter()
            .zip(0_u32..)
            .map(|(&score, index)| sort_key(score, index))
            .filter(|&key| key != 0)
            .collect();
        let take = k.min(keys.len());
        if take > 0 && take < keys.len() {
            keys.select_nth_unstable_by(take - 1, |a, b| b.cmp(a));
            keys.truncate(take);
        }
        keys.sort_unstable_by(|a, b| b.cmp(a));
        for (slot, key) in keys.iter().take(take).enumerate() {
            // The low word is `!index` (see `sort_key`); the truncation is the point.
            #[expect(clippy::cast_possible_truncation, reason = "takes the key's low word")]
            let id = !(*key as u32);
            let at = row * k + slot;
            result.ids[at] = id;
            result.scores[at] = values[id as usize];
        }
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::sort_key;

    #[test]
    fn keys_order_by_score_then_lower_index() {
        assert!(sort_key(2.0, 9) > sort_key(1.0, 0));
        assert!(sort_key(1.0, 0) > sort_key(1.0, 1));
        assert!(sort_key(-1.0, 0) > sort_key(-2.0, 0));
        assert_eq!(sort_key(-0.0, 3), sort_key(0.0, 3));
        assert_eq!(sort_key(f32::NAN, 0), 0);
        assert!(sort_key(f32::NEG_INFINITY, (super::MAX_N - 1) as u32) > 0);
        assert!(sort_key(f32::INFINITY, 0) < u64::MAX);
    }
}
