// SPDX-License-Identifier: Apache-2.0
//! The sm_80 body of [`super::wattn_enc_flash_f16`]; see the module docs there.
//!
//! Fragment layouts are those of `mma.m16n8k16.row.col` (PTX ISA, "Matrix Fragments for
//! mma.m16n8k16"): lane `l` holds rows `l / 4` and `l / 4 + 8` and columns `2 · (l % 4) + {0, 1}`
//! of each 8-column C tile, and two adjacent 8-key C tiles are one 16-key A fragment. Index
//! expressions follow mimizuku's `enc_flash` line by line.

use cuda_device::async_copy::{cp_async_cg_zfill_16, cp_async_commit_group, cp_async_wait_group};
use cuda_device::convert::cvt_f16x2_f32;
use cuda_device::wmma::{ldmatrix_x4, ldmatrix_x4_trans, mma_m16n8k16_f32_f16};
use cuda_device::{DisjointSlice, DynamicSharedArray, thread, warp};
use seq_macro::seq;

use super::{HEAD_DIM, KEY_TILE, TILE_ROW};

/// The score scale, `head_dim^-1/2` = 1/8: exact, so scaling scores or queries is the same.
const SCALE: f32 = 0.125;

/// Queues 16-byte `cp.async` copies of `rows` rows of [`HEAD_DIM`] halves into a staged tile:
/// tile row `r` takes `src[(first + r) · stride ..]` when `first + r < limit`, zeros otherwise.
///
/// A macro for scriptrs' reason: cuda-oxide types the shared pointer in the shared address
/// space, which a function parameter does not accept.
///
/// Safety: `dst` holds `rows` staged rows; every row below `limit` holds `HEAD_DIM` halves of
/// `src` at a 16-byte aligned address.
macro_rules! stage_tile {
    ($dst:expr, $src:expr, $stride:expr, $first:expr, $rows:expr, $limit:expr) => {{
        let (dst, src, stride): (*mut u16, *const u16, usize) = ($dst, $src, $stride);
        let (first, rows, limit): (usize, usize, usize) = ($first, $rows, $limit);
        let threads = thread::blockDim_x() as usize;
        let mut chunk = thread::threadIdx_x() as usize;
        while chunk < rows * (HEAD_DIM / 8) {
            let (r, part) = (chunk / (HEAD_DIM / 8), chunk % (HEAD_DIM / 8));
            let valid = first + r < limit;
            // A zero-size copy reads nothing, so an out-of-range row points at the base.
            let source = if valid {
                src.add((first + r) * stride + part * 8)
            } else {
                src
            };
            cp_async_cg_zfill_16(
                dst.add(r * TILE_ROW + part * 8).cast::<u32>(),
                source.cast::<u8>(),
                if valid { 16 } else { 0 },
            );
            chunk += threads;
        }
    }};
}

/// The kernel body: block `(query tile, head, window)`.
#[inline(always)]
#[expect(
    clippy::erasing_op,
    clippy::identity_op,
    clippy::eq_op,
    reason = "`seq!` unrolls each fragment loop with literal indices, so `0 * 8` or `2 * 0 + 1` read as constant arithmetic"
)]
pub(super) fn run(qkv: &[u16], out: &mut DisjointSlice<u16>, d: usize, frames: usize) {
    let tid = thread::threadIdx_x() as usize;
    let warps = thread::blockDim_x() as usize / 32;
    let block_rows = 16 * warps;
    let q0 = thread::blockIdx_x() as usize * block_rows;
    let (head, g) = (thread::blockIdx_y() as usize, thread::blockIdx_z() as usize);
    let (w, lane) = (tid / 32, tid % 32);
    let (gr, tq) = (lane / 4, lane % 4);
    let stride = 3 * d;
    // SAFETY: the launcher checks `qkv` holds `batch · frames` rows of `3d`, `head < d / 64`.
    let base = unsafe { qkv.as_ptr().add(g * frames * stride + head * HEAD_DIM) };

    let q_tile: *mut u16 = DynamicSharedArray::<u16>::get();
    // SAFETY: the launcher sizes dynamic shared memory with `shared_bytes(warps)`:
    // `block_rows` query rows, then keys [2][KEY_TILE], then values [2][KEY_TILE].
    let k_tiles = unsafe { q_tile.add(block_rows * TILE_ROW) };
    // SAFETY: as above.
    let v_tiles = unsafe { k_tiles.add(2 * KEY_TILE * TILE_ROW) };
    let tiles = frames.div_ceil(KEY_TILE);

    // SAFETY: the rows staged are inside `qkv` (limit `frames`), the K and V columns start `d`
    // and `2d` after Q, and every address is 16-byte aligned (`d` is a multiple of 64).
    unsafe {
        stage_tile!(q_tile, base, stride, q0, block_rows, frames);
        stage_tile!(k_tiles, base.add(d), stride, 0, KEY_TILE, frames);
        stage_tile!(v_tiles, base.add(2 * d), stride, 0, KEY_TILE, frames);
        cp_async_commit_group();
    }

    let mut qa = [[0u32; 4]; HEAD_DIM / 16];
    let mut o = [[0f32; 4]; HEAD_DIM / 8];
    let mut m = [f32::NEG_INFINITY; 2];
    let mut l = [0f32; 2];
    let mut kt = 0;
    while kt < tiles {
        let cur = kt % 2;
        // SAFETY: the next tile goes to the other buffer, which every warp finished reading
        // before the barrier that ended the previous iteration.
        unsafe {
            if kt + 1 < tiles {
                let next = (kt + 1) * KEY_TILE;
                let (kn, vn) = (
                    k_tiles.add((1 - cur) * KEY_TILE * TILE_ROW),
                    v_tiles.add((1 - cur) * KEY_TILE * TILE_ROW),
                );
                stage_tile!(kn, base.add(d), stride, next, KEY_TILE, frames);
                stage_tile!(vn, base.add(2 * d), stride, next, KEY_TILE, frames);
            }
            // Always commit, so "all but the newest group" is always this tile's group.
            cp_async_commit_group();
            cp_async_wait_group(1);
        }
        thread::sync_threads();
        // SAFETY: buffer `cur` of each double-buffered tile, inside dynamic shared memory.
        let keys = unsafe { k_tiles.add(cur * KEY_TILE * TILE_ROW) };
        // SAFETY: as above.
        let values = unsafe { v_tiles.add(cur * KEY_TILE * TILE_ROW) };
        if kt == 0 {
            seq!(KK in 0..4 {{
                let at = (w * 16 + lane % 16) * TILE_ROW + KK * 16 + (lane / 16) * 8;
                // SAFETY: a 16-byte row of this warp's staged queries, visible after the barrier.
                qa[KK] = unsafe { ldmatrix_x4(q_tile.add(at).cast::<u32>()) };
            }});
        }

        // S = Q Kᵀ for this warp's 16 rows and the tile's 64 keys: 8 tiles of 8 keys.
        let mut sc = [[0f32; 4]; KEY_TILE / 8];
        seq!(KK in 0..4 {{
            seq!(NP in 0..4 {{
                let r = NP * 16 + lane % 8 + (lane / 16) * 8;
                let c = KK * 16 + ((lane / 8) % 2) * 8;
                // SAFETY: a row of the resident key tile; all lanes execute the mma together.
                unsafe {
                    let b = ldmatrix_x4(keys.add(r * TILE_ROW + c).cast::<u32>());
                    sc[2 * NP] = mma_m16n8k16_f32_f16(sc[2 * NP], qa[KK], [b[0], b[1]]);
                    sc[2 * NP + 1] = mma_m16n8k16_f32_f16(sc[2 * NP + 1], qa[KK], [b[2], b[3]]);
                }
            }});
        }});

        // Online softmax. This lane holds rows gr (elements 0, 1) and gr + 8 (2, 3).
        let mut tmax = [f32::NEG_INFINITY; 2];
        seq!(NT in 0..8 {{
            seq!(E in 0..4 {{
                let key = kt * KEY_TILE + NT * 8 + 2 * tq + E % 2;
                sc[NT][E] = if key < frames { sc[NT][E] * SCALE } else { f32::NEG_INFINITY };
                tmax[E / 2] = tmax[E / 2].max(sc[NT][E]);
            }});
        }});
        let mut corr = [0f32; 2];
        seq!(R in 0..2 {{
            tmax[R] = tmax[R].max(warp::shuffle_xor_f32(tmax[R], 1));
            tmax[R] = tmax[R].max(warp::shuffle_xor_f32(tmax[R], 2));
            let mn = m[R].max(tmax[R]);
            corr[R] = (m[R] - mn).exp();
            m[R] = mn;
            l[R] *= corr[R];
        }});
        seq!(J in 0..8 {{
            o[J][0] *= corr[0];
            o[J][1] *= corr[0];
            o[J][2] *= corr[1];
            o[J][3] *= corr[1];
        }});
        let mut pa = [[0u32; 4]; KEY_TILE / 16];
        seq!(NT in 0..8 {{
            let p0 = (sc[NT][0] - m[0]).exp();
            let p1 = (sc[NT][1] - m[0]).exp();
            let p2 = (sc[NT][2] - m[1]).exp();
            let p3 = (sc[NT][3] - m[1]).exp();
            l[0] += p0 + p1;
            l[1] += p2 + p3;
            // The C layout of 8-key tiles 2kk and 2kk + 1 is the A layout of 16-key chunk kk.
            pa[NT / 2][(NT % 2) * 2] = cvt_f16x2_f32(p0, p1);
            pa[NT / 2][(NT % 2) * 2 + 1] = cvt_f16x2_f32(p2, p3);
        }});

        // O += P V, the values read transposed.
        seq!(KK in 0..4 {{
            seq!(DP in 0..4 {{
                let r = KK * 16 + lane % 8 + ((lane / 8) % 2) * 8;
                let c = DP * 16 + (lane / 16) * 8;
                // SAFETY: a row of the resident value tile; all lanes execute the mma together.
                unsafe {
                    let b = ldmatrix_x4_trans(values.add(r * TILE_ROW + c).cast::<u32>());
                    o[2 * DP] = mma_m16n8k16_f32_f16(o[2 * DP], pa[KK], [b[0], b[1]]);
                    o[2 * DP + 1] = mma_m16n8k16_f32_f16(o[2 * DP + 1], pa[KK], [b[2], b[3]]);
                }
            }});
        }});
        // Every warp is done with this tile before the next iteration refills the other buffer
        // and, one iteration later, this one.
        thread::sync_threads();
        kt += 1;
    }

    let words = out.as_mut_ptr().cast::<u32>();
    seq!(R in 0..2 {{
        l[R] += warp::shuffle_xor_f32(l[R], 1);
        l[R] += warp::shuffle_xor_f32(l[R], 2);
        let row = q0 + w * 16 + gr + R * 8;
        if row < frames {
            let at = ((g * frames + row) * d + head * HEAD_DIM + 2 * tq) / 2;
            seq!(J in 0..8 {{
                let word = cvt_f16x2_f32(o[J][2 * R] / l[R], o[J][2 * R + 1] / l[R]);
                // SAFETY: this lane's two columns of a row this block owns; the launcher checks
                // `out` holds `batch · frames` rows of `d`.
                unsafe { *words.add(at + J * 4) = word };
            }});
        }
    }});
}
