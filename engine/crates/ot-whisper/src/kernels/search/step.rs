//! [`SearchKernels`]: the `wsearch` launches of one decode step, and the token probabilities of
//! the alignment pass.
//!
//! [`SearchKernels::step`] queues, in order, `wsearch_rules`, `wsearch_argmax`,
//! `wsearch_sample`, `wsearch_logsoftmax_topk` and `wsearch_beam_apply`. Each kernel serves the
//! groups of its own `ctl` mode and returns at once for the rest, so one sequence (one captured
//! graph) serves any mix of greedy, sampled and beam groups; only the last kernel of a
//! group's mode writes `pos`. Every argument but the buffers' addresses is fixed for the lane.

use cudakit::cudarc::driver::{
    CudaFunction, CudaStream, CudaView, CudaViewMut, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};

use super::{SearchBuffers, SearchGeometry, SearchLane};
use crate::kernels::launch::u32_of;
use crate::kernels::{WhisperKernels, WhisperRuntime};

const RULES: &str = "wsearch_rules";
const ARGMAX: &str = "wsearch_argmax";
const SAMPLE: &str = "wsearch_sample";
const TOPK: &str = "wsearch_logsoftmax_topk";
const BEAM_APPLY: &str = "wsearch_beam_apply";
const TOKEN_PROB: &str = "wsearch_token_prob";

/// The `wsearch` entry points the host looks up.
pub const ENTRIES: &[&str] = &[RULES, ARGMAX, SAMPLE, TOPK, BEAM_APPLY, TOKEN_PROB];

/// Threads per block of every search kernel; `wsearch_logsoftmax_topk`'s shared lists are sized
/// for exactly this many (kernel `TOPK_THREADS`).
pub const THREADS: u32 = 256;

/// The loaded `wsearch` area.
#[derive(Debug)]
pub struct SearchKernels {
    rules: CudaFunction,
    argmax: CudaFunction,
    sample: CudaFunction,
    topk: CudaFunction,
    beam_apply: CudaFunction,
    token_prob: CudaFunction,
}

/// `count` blocks of [`THREADS`].
fn blocks(context: &'static str, count: usize) -> Result<LaunchConfig, Error> {
    Ok(LaunchConfig {
        grid_dim: (u32_of(context, count)?.max(1), 1, 1),
        block_dim: (THREADS, 1, 1),
        shared_mem_bytes: 0,
    })
}

/// A buffer's element count as the `u64` cuda-oxide passes after its pointer.
fn n<T>(view: &CudaView<'_, T>) -> u64 {
    view.len() as u64
}

/// The same for a mutable view.
fn n_mut<T>(view: &CudaViewMut<'_, T>) -> u64 {
    view.len() as u64
}

/// The geometry's `u32` launch arguments.
struct Dims {
    width: u32,
    positions: u32,
    vocab: u32,
    ctl_words: u32,
    gstate_words: u32,
    finished_slots: u32,
}

impl Dims {
    /// Checks the geometry and `bufs` against it, and `logits` when given.
    fn check(
        lane: &SearchLane<'_>,
        bufs: &SearchBuffers<'_>,
        logits: Option<usize>,
    ) -> Result<Self, Error> {
        let geo: &SearchGeometry = &lane.geo;
        geo.check()?;
        bufs.check(geo)?;
        if let Some(len) = logits {
            let want = element_count("logits", &[geo.rows(), geo.vocab])?;
            check_len("search logits", want, len)?;
        }
        Ok(Self {
            width: u32_of("search width", geo.width)?,
            positions: u32_of("search positions", geo.positions)?,
            vocab: u32_of("search vocabulary", geo.vocab)?,
            ctl_words: u32_of("search ctl words", geo.ctl_words)?,
            gstate_words: u32_of("search gstate words", geo.gstate_words)?,
            finished_slots: u32_of("search finished slots", geo.finished_slots)?,
        })
    }
}

impl SearchKernels {
    /// Loads the `wsearch` area.
    ///
    /// # Errors
    ///
    /// cudakit's error when the area is not compiled in or not built for this device.
    pub fn load(runtime: &WhisperRuntime) -> Result<Self, Error> {
        let kernels = runtime.load_embedded(WhisperKernels::Search)?;
        Ok(Self {
            rules: kernels.function(RULES)?,
            argmax: kernels.function(ARGMAX)?,
            sample: kernels.function(SAMPLE)?,
            topk: kernels.function(TOPK)?,
            beam_apply: kernels.function(BEAM_APPLY)?,
            token_prob: kernels.function(TOKEN_PROB)?,
        })
    }

    /// The search of one step: the five kernels in order over `logits` `[R][V]` (FP32, raw on
    /// entry, with the rules applied in place on exit).
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] or [`Error::Unsupported`] for buffers or rules that do not match
    /// the lane's geometry; a launch error.
    pub fn step(
        &self,
        stream: &CudaStream,
        logits: &mut CudaViewMut<'_, f32>,
        bufs: &mut SearchBuffers<'_>,
        lane: &SearchLane<'_>,
    ) -> Result<(), Error> {
        self.rules(stream, logits, bufs, lane)?;
        let logits = logits.as_view();
        choose(&self.argmax, stream, &logits, bufs, lane)?;
        choose(&self.sample, stream, &logits, bufs, lane)?;
        self.topk(stream, &logits, bufs, lane)?;
        self.beam_apply(stream, bufs, lane)
    }

    /// `wsearch_rules`: the logit rules in place and the no-speech probabilities.
    ///
    /// # Errors
    ///
    /// As [`Self::step`].
    pub fn rules(
        &self,
        stream: &CudaStream,
        logits: &mut CudaViewMut<'_, f32>,
        bufs: &mut SearchBuffers<'_>,
        lane: &SearchLane<'_>,
    ) -> Result<(), Error> {
        let d = Dims::check(lane, bufs, Some(logits.len()))?;
        let r = &lane.rules;
        let vocab = lane.geo.vocab;
        if r.no_speech as usize >= vocab || r.no_timestamps as usize + 1 >= vocab {
            return Err(Error::Unsupported {
                context: "search rules",
                reason: "no timestamp token or <|nospeech|> inside the vocabulary".to_owned(),
            });
        }
        let reads = [
            bufs.tok.as_view(),
            bufs.hist.as_view(),
            bufs.pos.as_view(),
            bufs.plen.as_view(),
        ];
        let (flags, gstate) = (bufs.flags.as_view(), bufs.gstate.as_view());
        let lens = [
            n_mut(logits),
            n(&reads[0]),
            n(&reads[1]),
            n(&reads[2]),
            n(&reads[3]),
            n(&flags),
            n(&bufs.ctl),
            n(&gstate),
            n_mut(&bufs.nsp),
            n(r.suppress),
            n(r.suppress_begin),
        ];
        let (f16, ngram) = (u32::from(r.f16_scores), r.no_repeat_ngram_size);
        let mut launch = stream.launch_builder(&self.rules);
        launch.arg(logits).arg(&lens[0]);
        for (view, len) in reads.iter().zip(&lens[1..5]) {
            launch.arg(view).arg(len);
        }
        launch
            .arg(&flags)
            .arg(&lens[5])
            .arg(&bufs.ctl)
            .arg(&lens[6]);
        launch
            .arg(&gstate)
            .arg(&lens[7])
            .arg(&mut bufs.nsp)
            .arg(&lens[8]);
        launch
            .arg(r.suppress)
            .arg(&lens[9])
            .arg(r.suppress_begin)
            .arg(&lens[10]);
        launch.arg(&d.width).arg(&d.positions).arg(&d.vocab);
        launch.arg(&d.ctl_words).arg(&d.gstate_words);
        launch.arg(&r.eot).arg(&r.no_speech).arg(&r.no_timestamps);
        launch.arg(&ngram).arg(&f16);
        // SAFETY: `wsearch_rules(logits, tok, hist, pos, plen, flags, ctl, gstate, nsp, suppress,
        // suppress_begin: slices; width, positions, vocab, ctl_words, gstate_words, eot,
        // no_speech, no_timestamps, ngram, f16_scores: u32)`, each slice as pointer and u64
        // length, every length checked against the geometry; one block per row.
        unsafe { launch.launch(blocks("rules rows", lane.geo.rows())?) }?;
        Ok(())
    }

    /// `wsearch_argmax`: the greedy groups' choices.
    ///
    /// # Errors
    ///
    /// As [`Self::step`].
    pub fn argmax(
        &self,
        stream: &CudaStream,
        logits: &CudaView<'_, f32>,
        bufs: &mut SearchBuffers<'_>,
        lane: &SearchLane<'_>,
    ) -> Result<(), Error> {
        choose(&self.argmax, stream, logits, bufs, lane)
    }

    /// `wsearch_sample`: the sampled groups' draws.
    ///
    /// # Errors
    ///
    /// As [`Self::step`].
    pub fn sample(
        &self,
        stream: &CudaStream,
        logits: &CudaView<'_, f32>,
        bufs: &mut SearchBuffers<'_>,
        lane: &SearchLane<'_>,
    ) -> Result<(), Error> {
        choose(&self.sample, stream, logits, bufs, lane)
    }

    /// `wsearch_logsoftmax_topk`: each alive beam's best `2W` candidates into the workspace.
    ///
    /// # Errors
    ///
    /// As [`Self::step`].
    pub fn topk(
        &self,
        stream: &CudaStream,
        logits: &CudaView<'_, f32>,
        bufs: &mut SearchBuffers<'_>,
        lane: &SearchLane<'_>,
    ) -> Result<(), Error> {
        let d = Dims::check(lane, bufs, Some(logits.len()))?;
        let b = bufs;
        let reads = [b.pos.as_view(), b.plen.as_view()];
        let (flags, score, gstate) = (b.flags.as_view(), b.score.as_view(), b.gstate.as_view());
        let lens = [
            n(logits),
            n(&reads[0]),
            n(&reads[1]),
            n(&flags),
            n(&score),
            n(&b.ctl),
            n(&gstate),
            n_mut(&b.cand_score),
            n_mut(&b.cand_token),
        ];
        let f16 = u32::from(lane.rules.f16_scores);
        let mut launch = stream.launch_builder(&self.topk);
        launch
            .arg(logits)
            .arg(&lens[0])
            .arg(&reads[0])
            .arg(&lens[1]);
        launch
            .arg(&reads[1])
            .arg(&lens[2])
            .arg(&flags)
            .arg(&lens[3]);
        launch.arg(&score).arg(&lens[4]).arg(&b.ctl).arg(&lens[5]);
        launch.arg(&gstate).arg(&lens[6]);
        launch
            .arg(&mut b.cand_score)
            .arg(&lens[7])
            .arg(&mut b.cand_token)
            .arg(&lens[8]);
        launch
            .arg(&d.width)
            .arg(&d.vocab)
            .arg(&d.ctl_words)
            .arg(&d.gstate_words);
        launch.arg(&f16);
        // SAFETY: `wsearch_logsoftmax_topk(logits, pos, plen, flags, score, ctl, gstate,
        // cand_score, cand_token: slices; width, vocab, ctl_words, gstate_words, f16_scores:
        // u32)`, lengths checked against the geometry; one block of exactly `THREADS` per row,
        // the size its shared lists are built for.
        unsafe { launch.launch(blocks("topk rows", lane.geo.rows())?) }?;
        Ok(())
    }

    /// `wsearch_beam_apply`: each beam group's step written to the lane and its finished store,
    /// from the candidates of [`Self::topk`].
    ///
    /// # Errors
    ///
    /// As [`Self::step`].
    pub fn beam_apply(
        &self,
        stream: &CudaStream,
        bufs: &mut SearchBuffers<'_>,
        lane: &SearchLane<'_>,
    ) -> Result<(), Error> {
        let d = Dims::check(lane, bufs, None)?;
        let b = bufs;
        let (cand_score, cand_token) = (b.cand_score.as_view(), b.cand_token.as_view());
        let lens = [
            n(&cand_score),
            n(&cand_token),
            n_mut(&b.tok),
            n_mut(&b.hist),
            n_mut(&b.pos),
            n_mut(&b.plen),
            n_mut(&b.flags),
            n_mut(&b.score),
            n_mut(&b.len),
            n(&b.ctl),
            n_mut(&b.gstate),
            n_mut(&b.fin_score),
            n_mut(&b.fin_len),
            n_mut(&b.fin_hist),
        ];
        let mut launch = stream.launch_builder(&self.beam_apply);
        launch
            .arg(&cand_score)
            .arg(&lens[0])
            .arg(&cand_token)
            .arg(&lens[1]);
        launch
            .arg(&mut b.tok)
            .arg(&lens[2])
            .arg(&mut b.hist)
            .arg(&lens[3]);
        launch
            .arg(&mut b.pos)
            .arg(&lens[4])
            .arg(&mut b.plen)
            .arg(&lens[5]);
        launch
            .arg(&mut b.flags)
            .arg(&lens[6])
            .arg(&mut b.score)
            .arg(&lens[7]);
        launch
            .arg(&mut b.len)
            .arg(&lens[8])
            .arg(&b.ctl)
            .arg(&lens[9]);
        launch
            .arg(&mut b.gstate)
            .arg(&lens[10])
            .arg(&mut b.fin_score)
            .arg(&lens[11]);
        launch
            .arg(&mut b.fin_len)
            .arg(&lens[12])
            .arg(&mut b.fin_hist)
            .arg(&lens[13]);
        launch
            .arg(&d.width)
            .arg(&d.positions)
            .arg(&d.ctl_words)
            .arg(&d.gstate_words);
        launch.arg(&d.finished_slots).arg(&lane.rules.eot);
        // SAFETY: `wsearch_beam_apply(cand_score, cand_token, tok, hist, pos, plen, flags, score,
        // len, ctl, gstate, fin_score, fin_len, fin_hist: slices; width, positions, ctl_words,
        // gstate_words, fin_slots, eot: u32)`, lengths checked against the geometry;
        // `positions <= 448` and the kernel clamps the width to 8, its shared snapshot's size;
        // one block per group.
        unsafe { launch.launch(blocks("beam groups", lane.geo.groups)?) }?;
        Ok(())
    }

    /// `wsearch_token_prob`: for every `FORCED` row, the probability of its next forced token
    /// into `forced.tprob` `[rows][positions]` at its fed position, then the row moves on (or is
    /// marked done at its sequence's last position). Raw `logits`, `[rows][vocab]`. The rows are
    /// an alignment pass's ([`crate::cuda::pass`]), not a decode lane's, so only the buffers the
    /// kernel touches are passed.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] for a buffer that does not match `geo`; a launch error.
    pub fn token_prob(
        &self,
        stream: &CudaStream,
        logits: &CudaView<'_, f32>,
        forced: &mut ForcedRows<'_>,
        geo: &ForcedGeometry,
    ) -> Result<(), Error> {
        let (rows, t) = (geo.rows, geo.positions);
        let table = element_count("token_prob tok", &[rows, t])?;
        check_len(
            "token_prob logits",
            element_count("logits", &[rows, geo.vocab])?,
            logits.len(),
        )?;
        check_len("token_prob tok", table, forced.tok.len())?;
        check_len("token_prob pos", rows, forced.pos.len())?;
        check_len("token_prob plen", rows, forced.plen.len())?;
        check_len("token_prob flags", rows, forced.flags.len())?;
        check_len("token_prob out", table, forced.tprob.len())?;
        if rows == 0 {
            return Ok(());
        }
        let dims = [
            u32_of("token_prob positions", t)?,
            u32_of("token_prob vocabulary", geo.vocab)?,
            geo.eot,
            u32::from(geo.f16_scores),
        ];
        let lens = [
            n(logits),
            n(&forced.tok),
            n_mut(&forced.pos),
            n(&forced.plen),
            n_mut(&forced.flags),
            n_mut(&forced.tprob),
        ];
        let mut launch = stream.launch_builder(&self.token_prob);
        launch
            .arg(logits)
            .arg(&lens[0])
            .arg(&forced.tok)
            .arg(&lens[1]);
        launch
            .arg(&mut forced.pos)
            .arg(&lens[2])
            .arg(&forced.plen)
            .arg(&lens[3]);
        launch
            .arg(&mut forced.flags)
            .arg(&lens[4])
            .arg(&mut forced.tprob)
            .arg(&lens[5]);
        for dim in &dims {
            launch.arg(dim);
        }
        // SAFETY: `wsearch_token_prob(logits, tok, pos, plen, flags, tprob: slices; positions,
        // vocab, eot, f16_scores: u32)`, each slice as pointer and u64 length, every length
        // checked against `rows` and `positions` (the kernel reads `tok` only below
        // `min(plen, positions)`); one block per row.
        unsafe { launch.launch(blocks("token_prob rows", rows)?) }?;
        Ok(())
    }
}

/// The rows `wsearch_token_prob` reads, moves and writes: `tok` and `tprob`
/// `[rows][positions]`, and `pos`, `plen` and `flags` `[rows]`.
#[derive(Debug)]
pub struct ForcedRows<'a> {
    /// Each row's forced sequence.
    pub tok: CudaView<'a, i32>,
    /// The fed position; the kernel moves it on.
    pub pos: CudaViewMut<'a, i32>,
    /// The sequence's length.
    pub plen: CudaView<'a, i32>,
    /// Flag words; the kernel sets `DONE` at a sequence's last position.
    pub flags: CudaViewMut<'a, u32>,
    /// At a row's fed position `p`, the probability of its token at `p + 1`.
    pub tprob: CudaViewMut<'a, f32>,
}

/// The sizes and rules of a `wsearch_token_prob` launch.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ForcedGeometry {
    /// Rows, one block each.
    pub rows: usize,
    /// Positions per row of `tok` and `tprob`.
    pub positions: usize,
    /// Logits per row.
    pub vocab: usize,
    /// `<|endoftext|>`: probabilities are over the ids below it.
    pub eot: u32,
    /// Round the logits to FP16 first (CTranslate2's FP16 arithmetic).
    pub f16_scores: bool,
}

/// `wsearch_argmax` or `wsearch_sample`: they share the parameter list.
fn choose(
    function: &CudaFunction,
    stream: &CudaStream,
    logits: &CudaView<'_, f32>,
    bufs: &mut SearchBuffers<'_>,
    lane: &SearchLane<'_>,
) -> Result<(), Error> {
    let d = Dims::check(lane, bufs, Some(logits.len()))?;
    let b = bufs;
    let plen = b.plen.as_view();
    let lens = [
        n(logits),
        n_mut(&b.tok),
        n_mut(&b.hist),
        n_mut(&b.pos),
        n(&plen),
        n_mut(&b.flags),
        n_mut(&b.score),
        n_mut(&b.len),
        n(&b.ctl),
        n_mut(&b.gstate),
    ];
    let f16 = u32::from(lane.rules.f16_scores);
    let mut launch = stream.launch_builder(function);
    launch.arg(logits).arg(&lens[0]);
    launch
        .arg(&mut b.tok)
        .arg(&lens[1])
        .arg(&mut b.hist)
        .arg(&lens[2]);
    launch
        .arg(&mut b.pos)
        .arg(&lens[3])
        .arg(&plen)
        .arg(&lens[4]);
    launch
        .arg(&mut b.flags)
        .arg(&lens[5])
        .arg(&mut b.score)
        .arg(&lens[6]);
    launch
        .arg(&mut b.len)
        .arg(&lens[7])
        .arg(&b.ctl)
        .arg(&lens[8]);
    launch.arg(&mut b.gstate).arg(&lens[9]);
    launch.arg(&d.width).arg(&d.positions).arg(&d.vocab);
    launch.arg(&d.ctl_words).arg(&d.gstate_words);
    launch.arg(&lane.rules.eot).arg(&f16);
    // SAFETY: `wsearch_argmax` and `wsearch_sample` share the parameter list (logits, tok,
    // hist, pos, plen, flags, score, len, ctl, gstate: slices; width, positions, vocab,
    // ctl_words, gstate_words, eot, f16_scores: u32), lengths checked against the
    // geometry; one block per group.
    unsafe { launch.launch(blocks("choice groups", lane.geo.groups)?) }?;
    Ok(())
}
