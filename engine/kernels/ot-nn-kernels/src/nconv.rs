// SPDX-License-Identifier: Apache-2.0
//! 1-D convolution glue of the wav2vec2 feature encoder and positional embedding
//! (area `nconv`).
//!
//! Activations are channel-last, `[batch · frames, channels]`, as every other encoder kernel
//! here; weights are tap-major, `w[o][k · c_in + c]`, the layout `ot-whisper`'s exporter gives
//! convolution weights (`ot_whisper::layout::conv_tap_major`). The convolutions themselves are
//! GEMMs over [`nconv_im2col1d`]'s operand, except the grouped positional convolution, whose
//! im2col would be `k · c_in` = 98,304 values per frame, so [`nconv_grouped`] sums directly.
//! Transformers 5.10.4 `modeling_wav2vec2.py`: `Wav2Vec2GroupNormConvLayer`,
//! `Wav2Vec2NoLayerNormConvLayer`, `Wav2Vec2PositionalConvEmbedding`, `Wav2Vec2SamePadLayer`.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};
use seq_macro::seq;

use crate::blocked::BlockedSum;
use crate::common::{f16_of, f32_of, rsqrt};

/// A convolution's GEMM operand for any kernel width, stride and padding, tap-major:
/// `cols[(g, t)][j · c_in + c] = x[g][t · stride + j - pad][c]`, zero outside the input.
///
/// `x` is `[batch · frames_in, c_in]` (the waveform is `c_in = 1`), `cols` is
/// `[batch · frames_out, k · c_in]`; a copy, bit for bit. One thread per element of `cols`, any
/// 1-D grid that covers it. The pattern of `wenc_im2col1` (`ot-whisper-kernels/src/wenc.rs`),
/// which is fixed at kernel 3, stride 1, padding 1.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn nconv_im2col1d(
    x: &[u16],
    mut cols: DisjointSlice<u16>,
    c_in: u32,
    frames_in: u32,
    frames_out: u32,
    k: u32,
    stride: u32,
    pad: u32,
) {
    let (c_in, frames_in, frames_out) = (c_in as usize, frames_in as usize, frames_out as usize);
    let (k, stride, pad) = (k as usize, stride as usize, pad as usize);
    let i = thread::index_1d().get();
    if let Some(slot) = cols.get_mut(thread::index_1d()) {
        let width = k * c_in;
        let (row, col) = (i / width, i % width);
        let (g, t) = (row / frames_out, row % frames_out);
        let (j, c) = (col / c_in, col % c_in);
        let at = t * stride + j;
        *slot = if at >= pad && at - pad < frames_in {
            x[(g * frames_in + at - pad) * c_in + c]
        } else {
            0
        };
    }
}

/// Channels per block of [`nconv_groupnorm_time`]: one per lane.
pub const NORM_CHANNELS: usize = 32;

/// Most warps a [`nconv_groupnorm_time`] block may have.
pub const NORM_MAX_WARPS: usize = 32;

/// Group norm with one group per channel, `GroupNorm(C, C)` (wav2vec2's first feature layer):
/// each channel of each item is normalised over its first `lens[g]` frames (clamped to `frames`;
/// an item of length 0 gives zeros) with FP32 statistics (mean, then biased variance, CUDA's
/// `rsqrtf`), then `· w[c] + b[c]`, rounded once to FP16. Frames at or past `lens[g]` are padding
/// of a shorter clip in a batch: they take no part in the statistics and are written as zeros,
/// which the next convolutions read as the silence a shorter clip's end is.
///
/// `x` and `out` are `[batch · frames, channels]`. Grid `(ceil(channels / 32), batch)`; lane `l`
/// of every warp owns channel `32 · blockIdx.x + l`, and the warps stride over time, so each warp
/// reads 32 adjacent channels of one frame. Each thread adds its frames in blocks ([`BlockedSum`]:
/// a 20 s clip's first layer gives it about 8,000 terms, past what a sequential FP32 sum keeps
/// exact), and the per-warp partial sums meet in shared memory and are added in warp order, the
/// same for every thread. Nothing depends on `frames` but where an item starts, so a clip's
/// output is the same in any batch.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn nconv_groupnorm_time(
    x: &[u16],
    w: &[u16],
    b: &[u16],
    lens: &[u32],
    mut out: DisjointSlice<u16>,
    channels: u32,
    frames: u32,
    eps: f32,
) {
    static mut PART: SharedArray<f32, { NORM_CHANNELS * NORM_MAX_WARPS }> = SharedArray::UNINIT;
    // SAFETY: a raw pointer to the block's shared array; each thread writes its own slot.
    let part = unsafe { SharedArray::as_raw_mut_ptr(&raw mut PART) };
    let (channels, frames) = (channels as usize, frames as usize);
    let tid = thread::threadIdx_x() as usize;
    let (warp, lane) = (tid / 32, tid % 32);
    let warps = thread::blockDim_x() as usize / 32;
    let c = thread::blockIdx_x() as usize * NORM_CHANNELS + lane;
    let g = thread::blockIdx_y() as usize;
    let valid = (lens[g] as usize).min(frames);
    let live = c < channels;
    let at = |t: usize| (g * frames + t) * channels + c;

    // `combine!(partial)` stores this thread's partial, then every thread adds its lane's
    // partials in warp order. A macro, not a closure: cuda-oxide types the shared pointer in the
    // shared address space, which cannot cross a call (scriptrs' note on `stage_rows!`). The
    // barriers are reached by every thread.
    macro_rules! combine {
        ($partial:expr) => {{
            let partial: f32 = $partial;
            thread::sync_threads();
            // SAFETY: `warp < warps <= NORM_MAX_WARPS`, `lane < 32`: this thread's own slot.
            unsafe { *part.add(warp * NORM_CHANNELS + lane) = partial };
            thread::sync_threads();
            let mut total = 0.0f32;
            let mut k = 0;
            while k < warps {
                // SAFETY: every warp wrote its slot before the barrier above.
                total += unsafe { *part.add(k * NORM_CHANNELS + lane) };
                k += 1;
            }
            total
        }};
    }

    let count = valid.max(1) as f32;
    let mut sum = BlockedSum::new();
    let mut t = warp;
    while live && t < valid {
        sum.add(f32_of(x[at(t)]));
        t += warps;
    }
    let mean = combine!(sum.finish()) / count;
    let mut var = BlockedSum::new();
    let mut t = warp;
    while live && t < valid {
        let v = f32_of(x[at(t)]) - mean;
        var.add(v * v);
        t += warps;
    }
    let rstd = rsqrt(combine!(var.finish()) / count + eps);
    if !live {
        return;
    }
    let (scale, shift) = (f32_of(w[c]), f32_of(b[c]));
    let mut t = warp;
    while t < frames {
        let value = if t < valid {
            (f32_of(x[at(t)]) - mean) * rstd * scale + shift
        } else {
            0.0
        };
        // SAFETY: the launcher checks `out` holds `batch · frames` rows of `channels`; element
        // `(g, t, c)` belongs to this thread alone.
        unsafe { *out.as_mut_ptr().add(at(t)) = f16_of(value) };
        t += warps;
    }
}

/// Output frames per [`nconv_grouped`] block.
pub const GROUPED_FRAMES: usize = 64;

/// Taps staged per step of [`nconv_grouped`].
pub const GROUPED_TAPS: usize = 4;

/// Most channels per group [`nconv_grouped`] takes (wav2vec2-base: 768 / 16 = 48).
pub const GROUPED_MAX_CHANNELS: usize = 64;

/// Threads per [`nconv_grouped`] block.
pub const GROUPED_THREADS: usize = 256;

/// Outputs per thread: a block's `GROUPED_FRAMES · GROUPED_MAX_CHANNELS` over its threads.
const GROUPED_PER_THREAD: usize = GROUPED_FRAMES * GROUPED_MAX_CHANNELS / GROUPED_THREADS;

/// The grouped 1-D convolution of wav2vec2's positional embedding, with its bias:
/// `out[(g, t)][o] = round(b[o] + Σ_j Σ_c w[o][j · cg + c] · x[g][t + j - pad][grp · cg + c])`,
/// `grp = o / cg`, `cg = channels / groups`, zero outside the input.
///
/// `lens[g]` is item `g`'s valid input frames (clamped to `frames_in`): input frames at or past
/// it read as zero, as the end of a clip does, so a clip padded in a batch gets the output of the
/// clip alone; output frames from there on are the padding's own and are not used.
///
/// `x` is `[batch · frames_in, channels]`, `out` `[batch · frames_out, channels]`; `w` is the
/// weight with weight norm folded at load, `[channels][k · cg]` tap-major. `frames_out` is the
/// host's: `frames_in + 2 · pad - k + 1`, less the one frame `Wav2Vec2SamePadLayer` drops for an
/// even `k` (wav2vec2-base: `k = 128`, `pad = 64`, 16 groups, `frames_out = frames_in`).
///
/// Grid `(ceil(frames_out / 64), groups, batch)`, [`GROUPED_THREADS`] threads, `cg` at most
/// [`GROUPED_MAX_CHANNELS`]. Each step stages [`GROUPED_TAPS`] taps of the group's weights and
/// the input frames they reach into shared memory; FP32 accumulation over taps, then channels.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn nconv_grouped(
    x: &[u16],
    w: &[u16],
    b: &[u16],
    lens: &[u32],
    mut out: DisjointSlice<u16>,
    channels: u32,
    groups: u32,
    frames_in: u32,
    frames_out: u32,
    k: u32,
    pad: u32,
) {
    const ROWS: usize = GROUPED_FRAMES + GROUPED_TAPS - 1;
    static mut XS: SharedArray<u16, { ROWS * GROUPED_MAX_CHANNELS }> = SharedArray::UNINIT;
    static mut WS: SharedArray<u16, { GROUPED_MAX_CHANNELS * GROUPED_TAPS * GROUPED_MAX_CHANNELS }> =
        SharedArray::UNINIT;
    // SAFETY: raw pointers to the block's shared arrays, written between barriers below.
    let (xs, ws) = unsafe {
        (
            SharedArray::as_raw_mut_ptr(&raw mut XS),
            SharedArray::as_raw_mut_ptr(&raw mut WS),
        )
    };
    let (channels, groups) = (channels as usize, groups as usize);
    let (frames_in, frames_out, k, pad) = (
        frames_in as usize,
        frames_out as usize,
        k as usize,
        pad as usize,
    );
    let cg = channels / groups;
    let t0 = thread::blockIdx_x() as usize * GROUPED_FRAMES;
    let grp = thread::blockIdx_y() as usize;
    let g = thread::blockIdx_z() as usize;
    let valid = (lens[g] as usize).min(frames_in);
    let tid = thread::threadIdx_x() as usize;
    let threads = thread::blockDim_x() as usize;
    let mut acc = [0f32; GROUPED_PER_THREAD];

    let mut j0 = 0;
    while j0 < k {
        thread::sync_threads();
        // Input frames t0 + j0 - pad + r for r < ROWS, the group's channels.
        let mut i = tid;
        while i < ROWS * cg {
            let (r, c) = (i / cg, i % cg);
            let at = t0 + j0 + r;
            let value = if at >= pad && at - pad < valid {
                x[(g * frames_in + at - pad) * channels + grp * cg + c]
            } else {
                0
            };
            // SAFETY: `r < ROWS`, `c < cg <= GROUPED_MAX_CHANNELS` (launcher).
            unsafe { *xs.add(r * GROUPED_MAX_CHANNELS + c) = value };
            i += threads;
        }
        // Weights of the group's outputs for taps j0 .. j0 + GROUPED_TAPS.
        let mut i = tid;
        while i < cg * GROUPED_TAPS * cg {
            let (o, rest) = (i / (GROUPED_TAPS * cg), i % (GROUPED_TAPS * cg));
            let (j, c) = (rest / cg, rest % cg);
            let value = if j0 + j < k {
                w[(grp * cg + o) * k * cg + (j0 + j) * cg + c]
            } else {
                0
            };
            // SAFETY: `o, c < cg <= GROUPED_MAX_CHANNELS`, `j < GROUPED_TAPS`.
            unsafe { *ws.add((o * GROUPED_TAPS + j) * GROUPED_MAX_CHANNELS + c) = value };
            i += threads;
        }
        thread::sync_threads();
        seq!(N in 0..16 {{
            let idx = tid + N * GROUPED_THREADS;
            if N < GROUPED_PER_THREAD && idx < GROUPED_FRAMES * cg {
                let (t, o) = (idx / cg, idx % cg);
                let mut sum = acc[N];
                let mut j = 0;
                while j < GROUPED_TAPS {
                    let mut c = 0;
                    while c < cg {
                        // SAFETY: inside the tiles staged above.
                        let (xv, wv) = unsafe {
                            (
                                *xs.add((t + j) * GROUPED_MAX_CHANNELS + c),
                                *ws.add((o * GROUPED_TAPS + j) * GROUPED_MAX_CHANNELS + c),
                            )
                        };
                        sum += f32_of(xv) * f32_of(wv);
                        c += 1;
                    }
                    j += 1;
                }
                acc[N] = sum;
            }
        }});
        j0 += GROUPED_TAPS;
    }

    seq!(N in 0..16 {{
        let idx = tid + N * GROUPED_THREADS;
        if N < GROUPED_PER_THREAD && idx < GROUPED_FRAMES * cg {
            let (t, o) = (t0 + idx / cg, idx % cg);
            if t < frames_out {
                let channel = grp * cg + o;
                // SAFETY: the launcher checks `out` holds `batch · frames_out` rows of
                // `channels`; output `(g, t, channel)` belongs to this thread alone.
                unsafe {
                    *out.as_mut_ptr().add((g * frames_out + t) * channels + channel) =
                        f16_of(acc[N] + f32_of(b[channel]));
                }
            }
        }
    }});
}
