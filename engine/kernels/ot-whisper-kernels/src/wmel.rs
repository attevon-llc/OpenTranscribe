// SPDX-License-Identifier: Apache-2.0
//! Device log-mel: framing, power and mel, range and padding (WN plan section 2.4, rows 26-28).
//!
//! Whisper's features from s16 PCM that is already on the device (D16), in both padding modes of
//! plan F13. The host runtime (`ot_whisper::mel::device`) runs, per batch of windows:
//!
//! 1. [`wmel_frames`]: each window's frames of raw samples `[B · rows][400]` FP32, read through a
//!    page table and reflected at the ends of the window's padded waveform, as numpy's
//!    `pad(mode="reflect")` in faster-whisper's `stft(center=True)`;
//! 2. an FP32 cuBLASLt product with the windowed DFT basis `[400][400]` (TF32 off, WN-8), giving
//!    each one-sided bin's real and imaginary part;
//! 3. [`wmel_power_mel_log`]: `re² + im²`, the sparse Slaney filters, `log10(max(·, 1e-10))`,
//!    and each frame's maximum;
//! 4. [`wmel_range`]: the window's maximum over the frames its mode names, the `max - 8` clamp,
//!    `(x + 4) / 4`, FP16 `[B][n_mels][3000]`, and 0.0 past the audio in the features-zero mode.
//!
//! Each window's geometry is a row of four `u32` in device memory (WN-3), written by the host:
//! `[samples, padded_len, max_frames, out_frames]` (`ot_whisper::mel::WindowFrames`). A frame
//! row at or past `max_frames` is never read downstream, so the kernels skip it.
//!
//! The semantics are faster-whisper 1.2.1's `FeatureExtractor` (`feature_extractor.py:198-230`)
//! and `pad_or_trim` (`audio.py:117-129`), MIT; `NOTICE` carries the licence. The framing and the
//! sparse mel follow speakrs' `fbank_frame_window` and `fbank_mel_sparse` in shape only.

use cuda_device::{DisjointSlice, SharedArray, kernel, thread};

use crate::common::{MAX_WARPS, block_max, f16_of};

unsafe extern "C" {
    /// libdevice's `log10f`, CUDA's `log10f` (2 ulp).
    fn __nv_log10f(x: f32) -> f32;
}

/// STFT length.
pub const N_FFT: usize = 400;
/// STFT hop.
pub const HOP: usize = 160;
/// One-sided bins.
pub const BINS: usize = N_FFT / 2 + 1;
/// `u32` words of a window's row in the geometry table.
pub const TABLE_WORDS: usize = 4;

/// numpy's reflect index into `len` samples for a pad of any width: periodic reflection with
/// period `2 (len - 1)` (`ot_whisper::mel::reflect`, checked against numpy there).
#[inline(always)]
fn reflect(index: i64, len: usize) -> usize {
    if len < 2 {
        return 0;
    }
    let period = 2 * (len as i64 - 1);
    let mut m = index % period;
    if m < 0 {
        m += period;
    }
    if m < len as i64 {
        m as usize
    } else {
        (period - m) as usize
    }
}

/// Frames of raw samples: `frames[b · rows + t][n] = pcm_b[reflect(160 t + n - 200)] / 32768`,
/// 0.0 where the reflected index falls in the window's zero padding (past its `samples`), and for
/// frames at or past `max_frames`.
///
/// `pages` holds the device address of each PCM page (`page_samples` s16 samples each), `starts`
/// each window's first sample counted from page 0, `table` each window's geometry row, `frames`
/// is `[B · rows][400]`. One thread per element of `frames`.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wmel_frames(
    pages: &[u64],
    starts: &[u64],
    table: &[u32],
    mut frames: DisjointSlice<f32>,
    page_samples: u32,
    rows: u32,
) {
    let (page_samples, rows) = (page_samples as u64, rows as usize);
    let i = thread::index_1d().get();
    if let Some(slot) = frames.get_mut(thread::index_1d()) {
        let (row, n) = (i / N_FFT, i % N_FFT);
        let (b, t) = (row / rows, row % rows);
        let geometry = &table[b * TABLE_WORDS..];
        let (samples, padded, max_frames) = (
            geometry[0] as usize,
            geometry[1] as usize,
            geometry[2] as usize,
        );
        *slot = 0.0;
        if t < max_frames {
            let j = reflect((t * HOP + n) as i64 - (N_FFT / 2) as i64, padded);
            if j < samples {
                let at = starts[b] + j as u64;
                let page = pages[(at / page_samples) as usize] as usize as *const i16;
                // SAFETY: the launcher checks every window lies inside the pages it passes and
                // that each page holds `page_samples` samples, so `at % page_samples` is inside
                // the page whose address the table holds.
                let sample = unsafe { *page.add((at % page_samples) as usize) };
                *slot = sample as f32 / 32768.0;
            }
        }
    }
}

/// Power, mel and `log10` of one frame per block: `logmel[b][m][t] = log10(max(Σ w · |X|², 1e-10))`
/// over the sparse filter `m`, and `frame_max[b · rows + t]` the maximum over the frame's mels.
///
/// `spec` is the product `[B · rows][400]` (bins 0..=200 real, then bins 1..=199 imaginary), the
/// filters are `first`, `count`, `offset` per mel and the concatenated `weights`; `logmel` is
/// `[B][n_mels][rows]`, `frame_max` `[B · rows]`. One block per frame row, any multiple of 32
/// threads (the launcher uses 128).
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wmel_power_mel_log(
    spec: &[f32],
    first: &[u32],
    count: &[u32],
    offset: &[u32],
    weights: &[f32],
    table: &[u32],
    mut logmel: DisjointSlice<f32>,
    mut frame_max: DisjointSlice<f32>,
    n_mels: u32,
    rows: u32,
) {
    static mut POWER: SharedArray<f32, BINS> = SharedArray::UNINIT;
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: raw pointers to this block's shared arrays.
    let (power, scratch) = unsafe {
        (
            SharedArray::as_raw_mut_ptr(&raw mut POWER),
            SharedArray::as_raw_mut_ptr(&raw mut SCRATCH),
        )
    };
    let (n_mels, rows) = (n_mels as usize, rows as usize);
    let row = thread::blockIdx_x() as usize;
    let (b, t) = (row / rows, row % rows);
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    // Uniform across the block, so returning skips no barrier another thread waits at.
    if t >= table[b * TABLE_WORDS + 2] as usize {
        return;
    }
    let bins = &spec[row * N_FFT..];
    let mut k = tid;
    while k < BINS {
        let re = bins[k];
        let im = if k == 0 || k == BINS - 1 {
            0.0
        } else {
            bins[BINS + k - 1]
        };
        // SAFETY: `k < BINS`, inside the shared array; each thread writes its own bins.
        unsafe { *power.add(k) = re * re + im * im };
        k += threads;
    }
    thread::sync_threads();
    let mut loudest = f32::NEG_INFINITY;
    let mut m = tid;
    while m < n_mels {
        let (start, len, at) = (first[m] as usize, count[m] as usize, offset[m] as usize);
        let mut energy = 0.0f32;
        for i in 0..len {
            // SAFETY: the launcher checks `first + count <= BINS` for every filter.
            energy += weights[at + i] * unsafe { *power.add(start + i) };
        }
        // SAFETY: `__nv_log10f` is a pure libdevice function defined for every `f32`.
        let value = unsafe { __nv_log10f(energy.max(1e-10)) };
        loudest = loudest.max(value);
        // SAFETY: the launcher checks `logmel` holds `B · n_mels · rows`; `(b, m, t)` is this
        // thread's own element.
        unsafe { *logmel.as_mut_ptr().add((b * n_mels + m) * rows + t) = value };
        m += threads;
    }
    // SAFETY: every thread of the block reaches this call; `scratch` is the block's.
    let loudest = unsafe { block_max(loudest, scratch) };
    if tid == 0 {
        // SAFETY: `row < B · rows`, the length the launcher checks; one writer per block.
        unsafe { *frame_max.as_mut_ptr().add(row) = loudest };
    }
}

/// Range and padding of one mel row of one window per block: the window's maximum over its first
/// `max_frames` frame maxima, then `out[b][m][t] = fp16((max(logmel, max - 8) + 4) / 4)` for
/// `t < out_frames` and 0.0 for the rest of the `frames` (3,000).
///
/// `logmel` is `[B][n_mels][rows]`, `frame_max` `[B · rows]`, `out` `[B][n_mels][frames]` FP16
/// bits. One block per `(b, m)`, block `b · n_mels + m`, any multiple of 32 threads (the launcher
/// uses 256). Every block of a window recomputes the same maximum in the same order, so all of
/// them agree bit for bit.
#[kernel]
#[expect(
    clippy::too_many_arguments,
    reason = "a kernel's parameter list is its launch ABI, mirrored by its launcher"
)]
pub fn wmel_range(
    logmel: &[f32],
    frame_max: &[f32],
    table: &[u32],
    mut out: DisjointSlice<u16>,
    n_mels: u32,
    rows: u32,
    frames: u32,
) {
    static mut SCRATCH: SharedArray<f32, MAX_WARPS> = SharedArray::UNINIT;
    // SAFETY: a raw pointer to the block's shared array; only `block_max` touches it.
    let scratch = unsafe { SharedArray::as_raw_mut_ptr(&raw mut SCRATCH) };
    let (n_mels, rows, frames) = (n_mels as usize, rows as usize, frames as usize);
    let block = thread::blockIdx_x() as usize;
    let b = block / n_mels;
    let (tid, threads) = (
        thread::threadIdx_x() as usize,
        thread::blockDim_x() as usize,
    );
    let geometry = &table[b * TABLE_WORDS..];
    let (max_frames, out_frames) = (geometry[2] as usize, geometry[3] as usize);
    let mut loudest = f32::NEG_INFINITY;
    let mut t = tid;
    while t < max_frames {
        loudest = loudest.max(frame_max[b * rows + t]);
        t += threads;
    }
    // SAFETY: every thread of the block reaches this call; `scratch` is the block's.
    let floor = unsafe { block_max(loudest, scratch) } - 8.0;
    let (source, target) = (block * rows, block * frames);
    let mut t = tid;
    while t < frames {
        let value = if t < out_frames {
            f16_of((logmel[source + t].max(floor) + 4.0) / 4.0)
        } else {
            0
        };
        // SAFETY: the launcher checks `out` holds `B · n_mels · frames`; `(block, t)` is this
        // thread's own element.
        unsafe { *out.as_mut_ptr().add(target + t) = value };
        t += threads;
    }
}
