//! Launchers of the `wsearch` and `walign` areas: logit rules, the greedy, sampled and beam
//! choices, token probabilities and alignment post-processing (WN plan section 2.4, rows 19-25).
//!
//! - [`step`]: [`SearchKernels`], the search of one decode step over the lane's device state
//!   (LN-C2 captures [`SearchKernels::step`] after the decoder step in each span's graph) and the
//!   token probabilities of the alignment replay (LN-C4).
//! - [`align`]: [`AlignKernels`], the alignment matrix of each replayed window (LN-C4).
//!
//! Host references: [`crate::reference::search`] (LN-C3) for every `wsearch` kernel, whose
//! decisions the kernels share as plain functions (`tests/wsearch_logic.rs`), and
//! [`crate::reference::align`] for `walign` and `wsearch_token_prob`.
//!
//! The lane buffers are LN-C1's table (plan section 5.0) as LN-C2 extends it: [`record`] holds
//! the `ctl` and `gstate` words the kernels read, `tests/wsearch_contract.rs` keeps it equal to
//! the kernel source and to [`crate::lane::state`], and a lane checks its buffers against
//! [`SearchGeometry`] once, so a captured step cannot index outside them.

pub mod align;
pub mod step;

use cudakit::cudarc::driver::{CudaView, CudaViewMut};
use cudakit::{Error, check_len, element_count};

pub use align::{AlignBatch, AlignGeometry, AlignKernels, PlacedItem};
pub use step::SearchKernels;

/// The `wsearch` entry points the host looks up.
pub const SEARCH_ENTRIES: &[&str] = step::ENTRIES;

/// The `walign` entry points the host looks up.
pub const ALIGN_ENTRIES: &[&str] = align::ENTRIES;

/// Candidates kept per row for a beam step: `2W` for the widest beam (kernel `MAX_K`).
pub const MAX_CANDIDATES: usize = 16;

/// The widest beam the kernels support (kernel `MAX_WIDTH`, [`crate::search::MAX_BEAM_SIZE`]).
pub const MAX_WIDTH: usize = 8;

/// The most positions a row may hold: the kernels size shared arrays with it (`MAX_POSITIONS`).
pub const MAX_POSITIONS: usize = 448;

/// The words of the lane records the search kernels read: the kernel source's
/// `wsearch::lane::{ctl, gstate}`.
///
/// LN-C1's `ctl` words `0..=5` are [`crate::lane::state::ctl`]'s; the rest, and `gstate`, are
/// LN-C2's additions to that table (plan section 5.0), mirrored here so this lane builds alone.
/// When LN-C2's lane state merges, these become re-exports of it.
pub mod record {
    /// Words of a group's `ctl` record.
    pub mod ctl {
        pub use crate::lane::state::ctl::{
            MAX_LENGTH, REPETITION_PENALTY, SEED_HI, SEED_LO, TEMPERATURE, WIDTH,
        };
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
        /// Words a record needs at least.
        pub const MIN_WORDS: usize = MODE + 1;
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
        /// Words a record needs at least.
        pub const MIN_WORDS: usize = PHASE + 1;
        /// The group is decoding.
        pub const RUNNING: u32 = 0;
        /// The group has finished.
        pub const DONE: u32 = 1;
    }
}

/// The lane's geometry as the search kernels see it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SearchGeometry {
    /// Groups `G`.
    pub groups: usize,
    /// Rows per group `W`.
    pub width: usize,
    /// Positions per row `T`, at most [`MAX_POSITIONS`].
    pub positions: usize,
    /// Vocabulary `V`: the length of a logits row.
    pub vocab: usize,
    /// Words per `ctl` record.
    pub ctl_words: usize,
    /// Words per `gstate` record.
    pub gstate_words: usize,
    /// Finished-hypothesis slots per group, `C + W - 1` (LN-C2's `finished_slots`).
    pub finished_slots: usize,
}

impl SearchGeometry {
    /// Rows `R = G × W`.
    #[must_use]
    pub fn rows(&self) -> usize {
        self.groups * self.width
    }

    /// Checks what the kernels assume of the geometry.
    ///
    /// # Errors
    ///
    /// [`Error::Unsupported`] naming the first value out of range.
    pub fn check(&self) -> Result<(), Error> {
        let refuse = |reason: &str| {
            Err(Error::Unsupported {
                context: "search geometry",
                reason: reason.to_owned(),
            })
        };
        if self.groups == 0 || self.width == 0 || self.vocab == 0 {
            return refuse("groups, width and vocabulary must be positive");
        }
        if self.positions == 0 || self.positions > MAX_POSITIONS {
            return refuse("positions must be in 1..=448 (the kernels' shared arrays)");
        }
        if self.ctl_words < record::ctl::MIN_WORDS || self.gstate_words < record::gstate::MIN_WORDS
        {
            return refuse("a ctl or gstate record is shorter than the words the kernels read");
        }
        if self.finished_slots == 0 {
            return refuse("a beam group needs at least one finished slot");
        }
        Ok(())
    }
}

/// What is fixed for a lane: its geometry and its rules.
#[derive(Debug, Clone, Copy)]
pub struct SearchLane<'a> {
    /// The geometry.
    pub geo: SearchGeometry,
    /// The lane-wide rules.
    pub rules: SearchRules<'a>,
}

/// The lane-wide rules: what every group of a lane shares (LN-C2's `LaneRules`).
#[derive(Debug, Clone, Copy)]
pub struct SearchRules<'a> {
    /// Ids banned at every step.
    pub suppress: &'a CudaView<'a, u32>,
    /// Ids banned at the first step (empty when `suppress_blank` is off).
    pub suppress_begin: &'a CudaView<'a, u32>,
    /// `<|endoftext|>`.
    pub eot: u32,
    /// `<|nospeech|>`.
    pub no_speech: u32,
    /// `<|notimestamps|>`; the timestamp tokens follow it to the end of the vocabulary.
    pub no_timestamps: u32,
    /// n-gram size that may not repeat; 0 disables.
    pub no_repeat_ngram_size: u32,
    /// Whether scores and log probabilities are rounded to FP16 (the GPU baseline) or kept FP32.
    pub f16_scores: bool,
}

/// The lane state buffers the search kernels read and write (plan section 5.0), and the beam
/// step's candidate workspace.
#[derive(Debug)]
pub struct SearchBuffers<'a> {
    /// `[R][T]` token ids.
    pub tok: CudaViewMut<'a, i32>,
    /// `[R][T]` history table.
    pub hist: CudaViewMut<'a, i32>,
    /// `[R]` fed positions.
    pub pos: CudaViewMut<'a, i32>,
    /// `[R]` prompt lengths.
    pub plen: CudaViewMut<'a, i32>,
    /// `[R]` flag words.
    pub flags: CudaViewMut<'a, u32>,
    /// `[R]` cumulative scores.
    pub score: CudaViewMut<'a, f32>,
    /// `[R]` generated lengths.
    pub len: CudaViewMut<'a, i32>,
    /// `[R]` no-speech probabilities (the group's first row).
    pub nsp: CudaViewMut<'a, f32>,
    /// `[G][ctl_words]` group options.
    pub ctl: CudaView<'a, u32>,
    /// `[G][gstate_words]` group counters.
    pub gstate: CudaViewMut<'a, u32>,
    /// `[G][F]` finished scores.
    pub fin_score: CudaViewMut<'a, f32>,
    /// `[G][F]` finished lengths.
    pub fin_len: CudaViewMut<'a, i32>,
    /// `[G][F][T]` finished history rows.
    pub fin_hist: CudaViewMut<'a, i32>,
    /// `[R][MAX_CANDIDATES]` candidate cumulative scores of a beam step (workspace).
    pub cand_score: CudaViewMut<'a, f32>,
    /// `[R][MAX_CANDIDATES]` candidate tokens of a beam step (workspace).
    pub cand_token: CudaViewMut<'a, u32>,
}

impl SearchBuffers<'_> {
    /// Checks every buffer against `geo`.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for the first buffer of the wrong length.
    pub fn check(&self, geo: &SearchGeometry) -> Result<(), Error> {
        let (r, g, t) = (geo.rows(), geo.groups, geo.positions);
        let f = geo.finished_slots;
        check_len("search tok", element_count("tok", &[r, t])?, self.tok.len())?;
        check_len(
            "search hist",
            element_count("hist", &[r, t])?,
            self.hist.len(),
        )?;
        for (context, len) in [
            ("search pos", self.pos.len()),
            ("search plen", self.plen.len()),
            ("search flags", self.flags.len()),
            ("search score", self.score.len()),
            ("search len", self.len.len()),
            ("search nsp", self.nsp.len()),
        ] {
            check_len(context, r, len)?;
        }
        check_len(
            "search ctl",
            element_count("ctl", &[g, geo.ctl_words])?,
            self.ctl.len(),
        )?;
        let gstate = element_count("gstate", &[g, geo.gstate_words])?;
        check_len("search gstate", gstate, self.gstate.len())?;
        check_len(
            "search fin_score",
            element_count("fin", &[g, f])?,
            self.fin_score.len(),
        )?;
        check_len(
            "search fin_len",
            element_count("fin", &[g, f])?,
            self.fin_len.len(),
        )?;
        let fin_hist = element_count("fin_hist", &[g, f, t])?;
        check_len("search fin_hist", fin_hist, self.fin_hist.len())?;
        let cands = element_count("candidates", &[r, MAX_CANDIDATES])?;
        check_len("search candidate scores", cands, self.cand_score.len())?;
        check_len("search candidate tokens", cands, self.cand_token.len())
    }
}
