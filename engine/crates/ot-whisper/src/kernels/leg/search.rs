//! Kernel-leg cases of the `wsearch` area: the recorded CTranslate2 runs replayed through the
//! device search, step by step, and judged as the plan's "search semantics" row (section 3.2).
//!
//! Every deterministic case of `ct2_search.json` is admitted as a group of a lane (many groups
//! at once, as the decode lane runs them); each step the host feeds every fed row the logits that
//! follow its fed token (the fixture's model is a table of them) and runs
//! `SearchKernels::step`. The finished groups' hypotheses are read back through the history
//! table. Rows (kernel, what is judged):
//!
//! - `wsearch_argmax`: greedy cases, sequences and scores against CTranslate2;
//! - `wsearch_beam_apply`: beam cases (through `wsearch_logsoftmax_topk`), the same;
//! - `wsearch_rules`: the no-speech probability of every case;
//! - `wsearch_sample`: sampled windows against the host reference's draws
//!   ([`decode_window`] with the same Philox keys), since CTranslate2's own draws cannot be
//!   replayed.

use std::path::Path;
use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream};

use super::goldens::{Case, Goldens};
use super::lane_image::LaneImage;
use super::{LegError, LegRow, judge};
use crate::kernels::WhisperRuntime;
use crate::kernels::search::{
    MAX_CANDIDATES, MAX_POSITIONS, MAX_WIDTH, SearchBuffers, SearchGeometry, SearchKernels,
    SearchLane, SearchRules,
};
use crate::lane::state::{ctl, gstate};
use crate::parity::{Agreement, ToleranceFile, compare_f32};
use crate::reference::search::{Arithmetic, BeamParams, Strategy, WindowSearch, decode_window};
use crate::search::Hypothesis;

/// Groups admitted per lane.
const GROUPS: usize = 64;

/// A replayed window: its hypotheses (`None` for a history that does not walk) and its
/// no-speech probability.
type Outcome = (Option<Vec<Hypothesis>>, f32);

/// One window to replay and what it must give.
struct Job<'g> {
    model: &'g str,
    prompt: Vec<u32>,
    search: WindowSearch,
    want: Vec<Hypothesis>,
    want_nsp: Option<f32>,
}

/// Every row of the search leg.
///
/// # Errors
///
/// [`LegError::Oracle`] for a missing or malformed fixture; a device error.
pub(crate) fn rows(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
    goldens: &Path,
) -> Result<Vec<LegRow>, LegError> {
    let goldens = Goldens::load(goldens)?;
    let kernels = SearchKernels::load(runtime)?;
    let (mut greedy, mut beam, mut sampled) = (Vec::new(), Vec::new(), Vec::new());
    for (model, case) in goldens.cases() {
        let job = deterministic(&goldens, model, case)?;
        if case.options.beam_size > 1 {
            &mut beam
        } else {
            &mut greedy
        }
        .push(job);
    }
    for (window, (model, case)) in (0u32..).zip(goldens.sampled()) {
        sampled.push(sampled_job(&goldens, model, case, window)?);
    }
    let mut rows = Vec::new();
    let mut nsp = (Vec::new(), Vec::new());
    for (kernel, jobs) in [
        ("wsearch_argmax", &greedy),
        ("wsearch_beam_apply", &beam),
        ("wsearch_sample", &sampled),
    ] {
        let got = replay(runtime.stream(), &kernels, &goldens, jobs)?;
        for (job, (_, device_nsp)) in jobs.iter().zip(&got) {
            if let Some(want) = job.want_nsp {
                nsp.0.push(*device_nsp);
                nsp.1.push(want);
            }
        }
        let case = format!("{} windows of ct2_search.json", jobs.len());
        rows.push(judge(kernel, case, agreement(jobs, &got), tolerances)?);
    }
    let case = format!("no-speech probability of {} windows", nsp.0.len());
    rows.push(judge(
        "wsearch_rules",
        case,
        compare_f32(&nsp.0, &nsp.1)?,
        tolerances,
    )?);
    Ok(rows)
}

fn deterministic<'g>(goldens: &Goldens, model: &'g str, case: &Case) -> Result<Job<'g>, LegError> {
    let want = case
        .sequences
        .iter()
        .zip(&case.scores)
        .map(|(tokens, score)| Hypothesis {
            tokens: tokens.clone(),
            score: *score,
        })
        .collect();
    Ok(Job {
        model,
        prompt: case.prompt.clone(),
        search: goldens.search(case, Arithmetic::F32)?,
        want,
        want_nsp: Some(case.no_speech_prob),
    })
}

/// A sampled case's options with four rows and a fixed seed, judged against the reference.
fn sampled_job<'g>(
    goldens: &Goldens,
    model: &'g str,
    case: &Case,
    window: u32,
) -> Result<Job<'g>, LegError> {
    let mut search = goldens.search(case, Arithmetic::F32)?;
    search.strategy = Strategy::Sample {
        temperature: case.options.sampling_temperature.unwrap_or(1.0),
        best_of: 4,
        seed: 0x5EED_0000_0000_0000 | u64::from(window),
        window,
    };
    let want = decode_window(&mut goldens.source(model), &case.prompt, &search)
        .map_err(|e| LegError::Oracle {
            path: "ct2_search.json".into(),
            reason: e.to_string(),
        })?
        .hypotheses;
    Ok(Job {
        model,
        prompt: case.prompt.clone(),
        search,
        want,
        want_nsp: None,
    })
}

/// Cases whose tokens differ count as differing; scores are compared where the tokens agree.
fn agreement(jobs: &[Job<'_>], got: &[Outcome]) -> Agreement {
    let (mut differing, mut max_abs, mut diff_sq, mut want_sq) = (0, 0.0f64, 0.0f64, 0.0f64);
    for (job, (hyps, _)) in jobs.iter().zip(got) {
        let same = hyps.as_ref().is_some_and(|h| {
            h.len() == job.want.len() && h.iter().zip(&job.want).all(|(a, b)| a.tokens == b.tokens)
        });
        if !same {
            differing += 1;
            continue;
        }
        for (a, b) in hyps.iter().flatten().zip(&job.want) {
            let d = f64::from((a.score - b.score).abs());
            max_abs = max_abs.max(d);
            diff_sq += d * d;
            want_sq += f64::from(b.score) * f64::from(b.score);
        }
    }
    Agreement {
        n: jobs.len(),
        max_ulp: None,
        max_scaled_excess: None,
        differing,
        rel_l2: if diff_sq == 0.0 {
            0.0
        } else {
            (diff_sq / want_sq.max(f64::MIN_POSITIVE)).sqrt()
        },
        max_abs,
    }
}

/// Replays `jobs` in lanes of [`GROUPS`] groups that share their lane-wide rules.
fn replay(
    stream: &Arc<CudaStream>,
    kernels: &SearchKernels,
    goldens: &Goldens,
    jobs: &[Job<'_>],
) -> Result<Vec<Outcome>, LegError> {
    let mut out: Vec<Option<Outcome>> = jobs.iter().map(|_| None).collect();
    let key = |j: &Job<'_>| {
        let r = &j.search.rules;
        (
            r.suppress.clone(),
            r.suppress_begin.clone(),
            r.no_repeat_ngram_size,
        )
    };
    let mut keys: Vec<_> = jobs.iter().map(key).collect();
    keys.sort();
    keys.dedup();
    for k in keys {
        let members: Vec<usize> = (0..jobs.len()).filter(|i| key(&jobs[*i]) == k).collect();
        for chunk in members.chunks(GROUPS) {
            let batch: Vec<&Job<'_>> = chunk.iter().map(|i| &jobs[*i]).collect();
            for (i, result) in chunk
                .iter()
                .zip(replay_lane(stream, kernels, goldens, &batch)?)
            {
                out[*i] = Some(result);
            }
        }
    }
    Ok(out
        .into_iter()
        .map(|r| r.unwrap_or((None, f32::NAN)))
        .collect())
}

/// The lane of one batch: admit, step until every group is done, read back.
fn replay_lane(
    stream: &Arc<CudaStream>,
    kernels: &SearchKernels,
    goldens: &Goldens,
    batch: &[&Job<'_>],
) -> Result<Vec<Outcome>, LegError> {
    let candidates = batch
        .iter()
        .map(|j| match j.search.strategy {
            Strategy::Beam { width, patience } => BeamParams::max_candidates(width, patience),
            Strategy::Sample { .. } => 1,
        })
        .max()
        .unwrap_or(1);
    let special = goldens.special()?;
    let geo = SearchGeometry {
        groups: batch.len(),
        width: MAX_WIDTH,
        positions: MAX_POSITIONS,
        vocab: special.vocab_size(),
        ctl_words: ctl::WORDS,
        gstate_words: gstate::WORDS,
        finished_slots: candidates + MAX_WIDTH - 1,
    };
    let mut image = LaneImage::new(geo);
    for (g, job) in batch.iter().enumerate() {
        image.admit(g, &job.prompt, &job.search)?;
    }
    let tables: Vec<_> = batch.iter().map(|j| goldens.source(j.model)).collect();
    let rules = &batch
        .first()
        .map(|j| j.search.rules.clone())
        .ok_or_else(|| LegError::Oracle {
            path: "search leg".into(),
            reason: "an empty batch".into(),
        })?;
    let suppress = stream.clone_htod(
        &rules
            .suppress
            .iter()
            .copied()
            .chain([u32::MAX])
            .collect::<Vec<_>>(),
    )?;
    let begin = stream.clone_htod(
        &rules
            .suppress_begin
            .iter()
            .copied()
            .chain([u32::MAX])
            .collect::<Vec<_>>(),
    )?;
    let mut dev = Device::upload(stream, &image)?;
    let mut logits = stream.alloc_zeros::<f32>(geo.rows() * geo.vocab)?;
    for _ in 0..2 * MAX_POSITIONS {
        dev.download(stream, &mut image)?;
        if (0..geo.groups).all(|g| image.done(g)) {
            break;
        }
        let mut host = vec![0.0f32; geo.rows() * geo.vocab];
        for (g, table) in tables.iter().enumerate() {
            for (r, token) in image.fed(g) {
                let row = table.row(token);
                host[r * geo.vocab..r * geo.vocab + row.len()].copy_from_slice(row);
            }
        }
        stream.memcpy_htod(&host, &mut logits)?;
        let (suppress, suppress_begin) = (
            suppress.slice(..rules.suppress.len()),
            begin.slice(..rules.suppress_begin.len()),
        );
        let lane = SearchLane {
            geo,
            rules: SearchRules {
                suppress: &suppress,
                suppress_begin: &suppress_begin,
                eot: special.eot,
                no_speech: special.no_speech,
                no_timestamps: special.no_timestamps,
                no_repeat_ngram_size: u32::try_from(rules.no_repeat_ngram_size).unwrap_or(u32::MAX),
                f16_scores: rules.arithmetic == Arithmetic::F16,
            },
        };
        kernels.step(stream, &mut logits.as_view_mut(), &mut dev.buffers(), &lane)?;
    }
    dev.download(stream, &mut image)?;
    Ok(batch
        .iter()
        .enumerate()
        .map(|(g, job)| (image.hypotheses(g, &job.search), image.nsp[g * geo.width]))
        .collect())
}

/// The lane's buffers on the device.
pub(super) struct Device {
    tok: CudaSlice<i32>,
    hist: CudaSlice<i32>,
    pos: CudaSlice<i32>,
    plen: CudaSlice<i32>,
    flags: CudaSlice<u32>,
    score: CudaSlice<f32>,
    len: CudaSlice<i32>,
    nsp: CudaSlice<f32>,
    ctl: CudaSlice<u32>,
    gstate: CudaSlice<u32>,
    fin_score: CudaSlice<f32>,
    fin_len: CudaSlice<i32>,
    fin_hist: CudaSlice<i32>,
    cand_score: CudaSlice<f32>,
    cand_token: CudaSlice<u32>,
}

impl Device {
    pub(super) fn upload(stream: &Arc<CudaStream>, i: &LaneImage) -> Result<Self, LegError> {
        let cands = i.geo.rows() * MAX_CANDIDATES;
        Ok(Self {
            tok: stream.clone_htod(&i.tok)?,
            hist: stream.clone_htod(&i.hist)?,
            pos: stream.clone_htod(&i.pos)?,
            plen: stream.clone_htod(&i.plen)?,
            flags: stream.clone_htod(&i.flags)?,
            score: stream.clone_htod(&i.score)?,
            len: stream.clone_htod(&i.len)?,
            nsp: stream.clone_htod(&i.nsp)?,
            ctl: stream.clone_htod(&i.ctl)?,
            gstate: stream.clone_htod(&i.gstate)?,
            fin_score: stream.clone_htod(&i.fin_score)?,
            fin_len: stream.clone_htod(&i.fin_len)?,
            fin_hist: stream.clone_htod(&i.fin_hist)?,
            cand_score: stream.alloc_zeros(cands)?,
            cand_token: stream.alloc_zeros(cands)?,
        })
    }

    pub(super) fn download(
        &self,
        stream: &Arc<CudaStream>,
        i: &mut LaneImage,
    ) -> Result<(), LegError> {
        i.tok = stream.clone_dtoh(&self.tok)?;
        i.hist = stream.clone_dtoh(&self.hist)?;
        i.pos = stream.clone_dtoh(&self.pos)?;
        i.plen = stream.clone_dtoh(&self.plen)?;
        i.flags = stream.clone_dtoh(&self.flags)?;
        i.score = stream.clone_dtoh(&self.score)?;
        i.len = stream.clone_dtoh(&self.len)?;
        i.nsp = stream.clone_dtoh(&self.nsp)?;
        i.gstate = stream.clone_dtoh(&self.gstate)?;
        i.fin_score = stream.clone_dtoh(&self.fin_score)?;
        i.fin_len = stream.clone_dtoh(&self.fin_len)?;
        i.fin_hist = stream.clone_dtoh(&self.fin_hist)?;
        Ok(())
    }

    pub(super) fn buffers(&mut self) -> SearchBuffers<'_> {
        SearchBuffers {
            tok: self.tok.as_view_mut(),
            hist: self.hist.as_view_mut(),
            pos: self.pos.as_view_mut(),
            plen: self.plen.as_view_mut(),
            flags: self.flags.as_view_mut(),
            score: self.score.as_view_mut(),
            len: self.len.as_view_mut(),
            nsp: self.nsp.as_view_mut(),
            ctl: self.ctl.as_view(),
            gstate: self.gstate.as_view_mut(),
            fin_score: self.fin_score.as_view_mut(),
            fin_len: self.fin_len.as_view_mut(),
            fin_hist: self.fin_hist.as_view_mut(),
            cand_score: self.cand_score.as_view_mut(),
            cand_token: self.cand_token.as_view_mut(),
        }
    }
}
