//! The chunk staging of the `wdec_cross_scores` / `wdec_cross_pv` kernels, run on a CPU.
//!
//! The kernels take every index from `engine/kernels/ot-whisper-kernels/src/wdec/staging.rs`;
//! this test includes the same file, so what is checked here is the arithmetic the device runs,
//! short of the loads and stores themselves (those are `tests/cross_bw_gpu.rs`'s, on a card):
//!
//! - the 16-byte quads the block's threads load put every word of a chunk of any length
//!   (1 to 64 rows, so the last chunk of 1,500 frames too) exactly once at the shared-memory word
//!   the one-word-at-a-time loop put it, so the staged chunk, and every score and sum read from
//!   it, is the same;
//! - each warp's stores hit 32 distinct banks (CUDA C++ Programming Guide, "Shared Memory");
//! - every chunk of every Whisper model's cross K/V slots starts on a whole quad, so no block
//!   falls to the NaN path the kernels take for an offset that does not;
//! - the probability pass's four entries per thread cover a group's `8 · 64` entries once.

#![expect(
    clippy::panic,
    reason = "a test helper outside #[test] fns: a chunk off a whole quad must fail the test"
)]
#![expect(
    unreachable_pub,
    reason = "the module below is the kernel crate's own source file, included by #[path]; its \
              `pub` items are that crate's, and `cargo xtask kernels check` pins its text"
)]

#[path = "../../../kernels/ot-whisper-kernels/src/wdec/staging.rs"]
mod staging;

use ot_whisper::xkv::{Half, XkvLayout};
use staging::{
    CHUNK_ROWS, QUADS_PER_THREAD, ROW_HALVES, ROW_PITCH, THREADS, in_chunk, quad_index,
    quad_offset, staged_word,
};

/// Shared-memory banks, one word wide.
const BANKS: usize = 32;

/// Words of one row of FP16 values in global memory.
const ROW_WORDS: usize = ROW_HALVES / 2;

/// The staged chunk the kernel's quads build from slot words `first_word..`: each entry is the
/// slot word it holds, `None` where nothing was stored; panics on a word stored twice.
fn staged_by_quads(first_word: usize, rows: usize) -> Vec<Option<usize>> {
    let Some(first) = quad_offset(first_word) else {
        panic!("word {first_word}: a chunk starts on a whole quad");
    };
    let mut dst = vec![None; CHUNK_ROWS * ROW_PITCH];
    for tid in 0..THREADS {
        for k in 0..QUADS_PER_THREAD {
            let i = quad_index(tid, k);
            if !in_chunk(i, rows) {
                continue;
            }
            for w in 0..4 {
                let slot = &mut dst[staged_word(i, w)];
                assert!(slot.is_none(), "word {w} of quad {i} stored over another");
                *slot = Some((first + i) * 4 + w);
            }
        }
    }
    dst
}

/// The staged chunk the word loop the kernels had before built: word `i` of the chunk to row
/// `i / 32`, word `i % 32`.
fn staged_by_words(first_word: usize, rows: usize) -> Vec<Option<usize>> {
    let mut dst = vec![None; CHUNK_ROWS * ROW_PITCH];
    for i in 0..rows * ROW_WORDS {
        dst[(i / ROW_WORDS) * ROW_PITCH + i % ROW_WORDS] = Some(first_word + i);
    }
    dst
}

#[test]
fn quads_stage_every_word_once_where_the_word_loop_did() {
    for rows in 0..=CHUNK_ROWS {
        for first_word in [0, 32, 2048, 2048 * 23 + 32 * 7] {
            assert_eq!(
                staged_by_quads(first_word, rows),
                staged_by_words(first_word, rows),
                "{rows} rows from word {first_word}"
            );
        }
    }
}

#[test]
fn a_warps_stores_hit_distinct_banks() {
    for warp in 0..THREADS / 32 {
        for k in 0..QUADS_PER_THREAD {
            for w in 0..4 {
                let mut banks: Vec<usize> = (0..32)
                    .map(|lane| staged_word(quad_index(warp * 32 + lane, k), w) % BANKS)
                    .collect();
                banks.sort_unstable();
                banks.dedup();
                assert_eq!(banks.len(), BANKS, "warp {warp}, quad {k}, word {w}");
            }
        }
    }
}

#[test]
fn every_whisper_chunk_starts_on_a_whole_quad() {
    // (decoder layers, heads): tiny, base, small, medium, large and turbo.
    let models = [(4, 6), (6, 8), (12, 12), (24, 16), (32, 20), (4, 20)];
    for (layers, heads) in models {
        for frames in [1500, 1000, 64, 1] {
            let layout = XkvLayout {
                slots: 3,
                layers,
                heads,
                frames,
                head_dim: ROW_HALVES,
            };
            for slot in 0..layout.slots {
                for layer in 0..layers {
                    for half in [Half::K, Half::V] {
                        for head in 0..heads {
                            let block = layout.head_block(slot, layer, half, head);
                            for chunk in 0..frames.div_ceil(CHUNK_ROWS) {
                                let word = (block + chunk * CHUNK_ROWS * ROW_HALVES) / 2;
                                assert_eq!(
                                    quad_offset(word).map(|q| q * 4),
                                    Some(word),
                                    "{layers} layers, {heads} heads, {frames} frames"
                                );
                            }
                        }
                    }
                }
            }
        }
    }
    for word in [1, 2, 3, 6, 33] {
        assert_eq!(quad_offset(word), None, "word {word}");
    }
}

#[test]
fn the_probability_pass_covers_a_group_once() {
    let entries = 8 * CHUNK_ROWS;
    let mut seen = vec![0u8; entries];
    for tid in 0..THREADS {
        for k in 0..QUADS_PER_THREAD {
            seen[quad_index(tid, k)] += 1;
        }
    }
    assert!(seen.iter().all(|n| *n == 1));
}
