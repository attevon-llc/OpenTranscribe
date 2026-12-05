// SPDX-License-Identifier: Apache-2.0
//! The lane device state as the search kernels read it: flag bits, the words of a group's `ctl`
//! and `gstate` records, and the geometry every launch passes.
//!
//! These mirror `ot_whisper::lane::state` (`flag`, `ctl`, `gstate`; WN plan section 5.0, extended
//! by LN-C2), and `ot-whisper`'s `tests/wsearch_contract.rs` fails when the two differ. Record
//! strides are launch arguments, so a longer record needs no kernel change.

/// Bits of a row's `flags` word.
pub mod flag {
    /// The row holds a hypothesis.
    pub const ACTIVE: u32 = 1;
    /// The row has finished.
    pub const DONE: u32 = 1 << 1;
    /// Cross-attention probabilities of the alignment heads are captured for it.
    pub const CAPTURE: u32 = 1 << 2;
    /// Timestamp rules apply.
    pub const TIMESTAMPS: u32 = 1 << 3;
    /// Tokens are forced (the alignment replay), not chosen.
    pub const FORCED: u32 = 1 << 4;
}

/// Words of a group's `ctl` record.
pub mod ctl {
    /// Beam width or rows used, `u32`.
    pub const WIDTH: usize = 0;
    /// Sampling temperature, `f32`.
    pub const TEMPERATURE: usize = 1;
    /// Repetition penalty, `f32` (1 disables).
    pub const REPETITION_PENALTY: usize = 2;
    /// Sampling seed, low word.
    pub const SEED_LO: usize = 3;
    /// Sampling seed, high word.
    pub const SEED_HI: usize = 4;
    /// Decoding steps allowed, `u32`.
    pub const MAX_LENGTH: usize = 5;
    /// Length penalty, `f32`.
    pub const LENGTH_PENALTY: usize = 6;
    /// Finished candidates that end a beam window, `round(W × patience)`.
    pub const CANDIDATES: usize = 7;
    /// Hypotheses returned.
    pub const NUM_HYPOTHESES: usize = 8;
    /// Index of `<|startoftranscript|>` in the prompt.
    pub const SOT_INDEX: usize = 9;
    /// Max initial timestamp index.
    pub const MAX_INITIAL_TIMESTAMP: usize = 10;
    /// Window index of the sampling key.
    pub const WINDOW: usize = 11;
    /// How the rows choose: [`MODE_BEAM`], [`MODE_GREEDY`] or [`MODE_SAMPLE`].
    pub const MODE: usize = 12;

    /// Beam search over `WIDTH` beams.
    pub const MODE_BEAM: u32 = 0;
    /// One greedy row.
    pub const MODE_GREEDY: u32 = 1;
    /// `WIDTH` sampled rows.
    pub const MODE_SAMPLE: u32 = 2;
}

/// Words of a group's `gstate` record: the search counters kept between steps.
pub mod gstate {
    /// Hypotheses finished so far.
    pub const FINISHED: usize = 0;
    /// 1 once a top beam candidate has finished.
    pub const TOP_FINISHED: usize = 1;
    /// Finished candidates held in `fin_*`.
    pub const STORED: usize = 2;
    /// [`RUNNING`] or [`DONE`].
    pub const STATUS: usize = 3;
    /// 0 while the prompt is fed, 1 once the first token has been chosen.
    pub const PHASE: usize = 4;

    /// The group is decoding.
    pub const RUNNING: u32 = 0;
    /// The group has finished.
    pub const DONE: u32 = 1;
}

/// Positions a row holds at most (`max_target_positions`); sizes the shared arrays.
pub const MAX_POSITIONS: usize = 448;

/// The lane geometry and lane-wide constants every search launch passes.
#[derive(Clone, Copy)]
pub struct Geometry {
    /// Rows per group `W` of the lane.
    pub width: usize,
    /// Positions per row `T`.
    pub positions: usize,
    /// Vocabulary `V`, the logits row length.
    pub vocab: usize,
    /// Rows `R` of the lane (bounds every history entry).
    pub rows: usize,
    /// Words per `ctl` record.
    pub ctl_words: usize,
    /// Words per `gstate` record.
    pub gstate_words: usize,
}

impl Geometry {
    /// Group `g`'s `ctl` word `i`.
    #[inline(always)]
    pub fn ctl(&self, ctl: &[u32], g: usize, i: usize) -> u32 {
        ctl[g * self.ctl_words + i]
    }

    /// Index of group `g`'s `gstate` word `i`.
    #[inline(always)]
    pub fn gs(&self, g: usize, i: usize) -> usize {
        g * self.gstate_words + i
    }

    /// The token at position `j` of row `r`'s hypothesis, through the history table; `u32::MAX`
    /// for an entry outside the lane, which only a corrupt state holds.
    #[inline(always)]
    pub fn token_at(&self, tok: &[i32], hist: &[i32], r: usize, j: usize) -> u32 {
        let src = hist[r * self.positions + j] as usize;
        if src < self.rows {
            tok[src * self.positions + j] as u32
        } else {
            u32::MAX
        }
    }
}
