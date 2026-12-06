// SPDX-License-Identifier: Apache-2.0
//! FP16 conversions, the two activation precisions, block reductions and the libdevice reciprocal square root shared by the
//! areas.
//!
//! The same helpers as `ot-whisper-kernels/src/common.rs` (mimizuku `kernels/whisper.cu:17-47`
//! at `0a0aced`), repeated because cudakit-build gives each kernel crate its own workspace and
//! lockfile and allows no path dependency (each area's source hash covers its own crate only).
//! Keep the two files' arithmetic identical: FP16 storage, FP32 arithmetic,
//! round-to-nearest-even on every store.

use cuda_device::{thread, warp};

unsafe extern "C" {
    /// libdevice's reciprocal square root, CUDA's `rsqrtf`, as `wenc_layernorm` calls it
    /// (`ot-whisper-kernels/src/wenc.rs`), so the normalising kernels here round the same way.
    fn __nv_rsqrtf(x: f32) -> f32;
}

/// `1 / sqrt(x)` as CUDA's `rsqrtf`.
#[inline(always)]
pub fn rsqrt(x: f32) -> f32 {
    // SAFETY: `__nv_rsqrtf` is a pure libdevice function defined for every `f32`.
    unsafe { __nv_rsqrtf(x) }
}

/// Most warps a block may have (1024 threads); the size of a reduction's scratch.
pub const MAX_WARPS: usize = 32;

/// The FP32 value of FP16 bits (exact).
#[inline(always)]
pub fn f32_of(bits: u16) -> f32 {
    f16::from_bits(bits) as f32
}

/// `value` rounded to the nearest FP16, as bits; past ±65504 it overflows to infinity, as
/// PyTorch's `half()` does.
#[inline(always)]
pub fn f16_of(value: f32) -> u16 {
    (value as f16).to_bits()
}

/// `value` rounded through FP16 and back: mimizuku's `rh`, where PyTorch keeps an FP16
/// intermediate.
#[inline(always)]
pub fn round_f16(value: f32) -> f32 {
    f32_of(f16_of(value))
}

/// The two FP32 values of a packed FP16 pair, low half first.
#[inline(always)]
pub fn pair_of(word: u32) -> (f32, f32) {
    (f32_of(word as u16), f32_of((word >> 16) as u16))
}

/// Two FP32 values rounded to FP16 and packed, `lo` in the low half.
#[inline(always)]
pub fn word_of(lo: f32, hi: f32) -> u32 {
    f16_of(lo) as u32 | (f16_of(hi) as u32) << 16
}

/// An activation element of a kernel that runs in either precision: FP16 bits (`u16`), the
/// device's default, or FP32, the encoders' FP32 mode (GLiNER's backbone, lane RF-E4).
/// Arithmetic is FP32 either way; [`Act::store`] rounds once to FP16 or keeps the value.
pub trait Act: Copy {
    /// A quiet NaN, the value a row an out-of-range index names gets.
    const NAN: Self;
    /// The FP32 value.
    fn load(self) -> f32;
    /// `value` as stored: rounded to the nearest FP16, or kept.
    fn store(value: f32) -> Self;
}

impl Act for u16 {
    const NAN: Self = 0x7e00;

    #[inline(always)]
    fn load(self) -> f32 {
        f32_of(self)
    }

    #[inline(always)]
    fn store(value: f32) -> Self {
        f16_of(value)
    }
}

impl Act for f32 {
    const NAN: Self = f32::NAN;

    #[inline(always)]
    fn load(self) -> f32 {
        self
    }

    #[inline(always)]
    fn store(value: f32) -> Self {
        value
    }
}

/// Combines `value` over the whole block with `combine` and returns the result to every thread.
///
/// Each warp
/// reduces with an xor butterfly, then every warp reduces the partials the same way, so every
/// thread gets the same bits (IEEE addition and `max` are commutative). Missing warps contribute
/// `identity`. The leading barrier lets one scratch serve consecutive reductions.
///
/// # Safety
///
/// Every thread of the block must call it (it has barriers), the block must have a multiple of
/// 32 threads, and `scratch` must point at [`MAX_WARPS`] slots of shared memory that nothing else
/// uses meanwhile.
#[inline(always)]
pub unsafe fn block_reduce(
    value: f32,
    identity: f32,
    scratch: *mut f32,
    combine: impl Fn(f32, f32) -> f32,
) -> f32 {
    let mut v = value;
    let mut offset = 16u32;
    while offset > 0 {
        v = combine(v, warp::shuffle_xor_f32(v, offset));
        offset >>= 1;
    }
    let warp_index = thread::threadIdx_x() as usize / 32;
    let lane = warp::lane_id() as usize;
    let warps = thread::blockDim_x() as usize / 32;
    thread::sync_threads();
    if lane == 0 {
        // SAFETY: `warp_index < MAX_WARPS` because a block has at most 1024 threads.
        unsafe { *scratch.add(warp_index) = v };
    }
    thread::sync_threads();
    v = if lane < warps {
        // SAFETY: every warp wrote its slot before the barrier above; `lane < 32 = MAX_WARPS`.
        unsafe { *scratch.add(lane) }
    } else {
        identity
    };
    let mut offset = 16u32;
    while offset > 0 {
        v = combine(v, warp::shuffle_xor_f32(v, offset));
        offset >>= 1;
    }
    v
}

/// The sum of `value` over the block.
///
/// # Safety
///
/// As [`block_reduce`].
#[inline(always)]
pub unsafe fn block_sum(value: f32, scratch: *mut f32) -> f32 {
    // SAFETY: the caller upholds `block_reduce`'s contract.
    unsafe { block_reduce(value, 0.0, scratch, |a, b| a + b) }
}

/// The maximum of `value` over the block.
///
/// # Safety
///
/// As [`block_reduce`].
#[inline(always)]
pub unsafe fn block_max(value: f32, scratch: *mut f32) -> f32 {
    // SAFETY: the caller upholds `block_reduce`'s contract.
    unsafe { block_reduce(value, f32::NEG_INFINITY, scratch, f32::max) }
}
