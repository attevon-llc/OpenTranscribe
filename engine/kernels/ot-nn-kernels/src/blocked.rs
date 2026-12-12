// SPDX-License-Identifier: Apache-2.0
//! The sum order of the long FP32 reductions one thread makes over its own terms
//! (`nconv_groupnorm_time`, `npool_mean`).
//!
//! A sequential sum of `n` terms carries a rounding error that grows with `n`: past about 4,000
//! terms the tail shows, and at 25,000 it is a defect (OpenProcessor's `04_kernel_lessons.md`,
//! "What the blocked sums taught"). [`BlockedSum`] adds 16 terms into a block sum, 16 block sums
//! into a group sum and the group sums into the total, so the error grows as `16 + 16 + n / 256`,
//! the tiled reduction of production libraries (CUTLASS's split-K partial sums, NumPy's pairwise
//! sum). It needs no shared memory, no barrier and no other thread mapping, so a kernel keeps one
//! thread per output and its batch-invariant bits.
//!
//! Plain arithmetic with no device intrinsics, so `ot-nn/tests/kernel_numerics` includes this
//! file and its host emulations run the same lines the device runs.

/// Terms per block, and blocks per group.
pub const SPAN: u32 = 16;

/// An FP32 running sum in blocks: see the module documentation. The order of the additions:
///
/// - a block is `((0 + a₀) + a₁) + …` over its 16 terms;
/// - a group is `((0 + b₀) + b₁) + …` over its 16 blocks;
/// - the total is `((0 + g₀) + g₁) + …` over the groups;
/// - [`finish`](Self::finish) is `total + (group + block)` for the groups and blocks still open,
///   which is the same sum as treating a short block or group as a full one.
#[derive(Clone, Copy)]
pub struct BlockedSum {
    block: f32,
    group: f32,
    total: f32,
    in_block: u32,
    in_group: u32,
}

impl BlockedSum {
    /// An empty sum.
    #[inline(always)]
    pub const fn new() -> Self {
        Self {
            block: 0.0,
            group: 0.0,
            total: 0.0,
            in_block: 0,
            in_group: 0,
        }
    }

    /// Adds the next term.
    #[inline(always)]
    pub fn add(&mut self, term: f32) {
        self.block += term;
        self.in_block += 1;
        if self.in_block == SPAN {
            self.group += self.block;
            self.block = 0.0;
            self.in_block = 0;
            self.in_group += 1;
            if self.in_group == SPAN {
                self.total += self.group;
                self.group = 0.0;
                self.in_group = 0;
            }
        }
    }

    /// The sum of every term added.
    #[inline(always)]
    pub fn finish(self) -> f32 {
        self.total + (self.group + self.block)
    }
}
