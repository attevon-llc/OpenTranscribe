//! One group's search step on the lane arrays: the host reference of `wsearch_rules`,
//! `wsearch_logsoftmax_topk`, `wsearch_argmax` / `wsearch_sample` and `wsearch_beam_apply`
//! (plan section 2.4, rows 19-23), given the step's logits.
//!
//! The decisions are LN-C3's ([`beam_step`], [`crate::reference::search::RowRule::decide`]);
//! only where they are written differs. A beam reorder copies history rows (WN-6), never a cache;
//! a finished hypothesis is recorded as a snapshot of its history row.
//!
//! The prompt is fed to a group's first row. At the step that reads the prompt's last token the
//! group makes its first choice, from that row's logits, for every row it uses: the other rows'
//! histories point at the first row for the prompt positions.

use super::LaneArrays;
use crate::lane::LaneError;
use crate::lane::admit::{GroupCtl, LaneRules};
use crate::lane::history::walk;
use crate::lane::state::{ctl, flag, gstate};
use crate::reference::search::{BeamCounters, BeamStep, LogitRules, beam_step};

/// A group's search step, once its rows' logits for this step are known (`logits[r]` for each
/// row stepped). Groups without an active first row, and alignment replays (`FORCED`), are
/// skipped, as the search kernels skip them.
///
/// # Errors
///
/// [`LaneError::Device`] when the state is inconsistent (a missing logit row, a broken history).
pub fn group_step(
    a: &mut LaneArrays,
    lane_rules: &LaneRules,
    g: usize,
    logits: &[Option<Vec<f32>>],
) -> Result<(), LaneError> {
    let w = a.shape.width;
    let row0 = g * w;
    if a.flags[row0] & flag::ACTIVE == 0
        || a.flags[row0] & flag::FORCED != 0
        || a.gstate[g][gstate::STATUS] == gstate::DONE
    {
        return Ok(());
    }
    let c = GroupCtl::from_words(&a.ctl[g]);
    let plen = usize::try_from(a.plen[row0]).map_err(|_| corrupt("prompt length"))?;
    let timestamps = a.flags[row0] & flag::TIMESTAMPS != 0;
    let rules = lane_rules.with(
        c.repetition_penalty,
        timestamps.then_some(c.max_initial_timestamp),
    );
    let mut g_step = GroupStep {
        a,
        lane: lane_rules,
        rules: &rules,
        c,
        g,
        row0,
        plen,
    };
    if g_step.a.gstate[g][gstate::PHASE] == 0 {
        let first = logits
            .get(row0)
            .and_then(Option::as_ref)
            .ok_or_else(|| corrupt("logits"))?;
        g_step.prompt_step(first)
    } else if c.mode == ctl::MODE_BEAM {
        g_step.beam(logits)
    } else {
        g_step.rows(logits)
    }
}

fn corrupt(what: &str) -> LaneError {
    LaneError::Device(format!("inconsistent lane state: {what}"))
}

fn index(value: i32, what: &str) -> Result<usize, LaneError> {
    usize::try_from(value).map_err(|_| corrupt(what))
}

struct GroupStep<'a> {
    a: &'a mut LaneArrays,
    lane: &'a LaneRules,
    rules: &'a LogitRules,
    c: GroupCtl,
    g: usize,
    row0: usize,
    plen: usize,
}

impl GroupStep<'_> {
    fn t(&self) -> usize {
        self.a.shape.positions
    }

    /// The generated tokens of row `r`, up to and including its position `p`.
    fn generated(&self, r: usize, p: usize) -> Result<Vec<u32>, LaneError> {
        let t = self.t();
        walk(
            &self.a.tok,
            t,
            0,
            &self.a.hist[r * t..(r + 1) * t],
            self.plen..p + 1,
        )
        .ok_or_else(|| corrupt("history"))
    }

    fn row_flags(&self) -> u32 {
        flag::ACTIVE | (self.a.flags[self.row0] & flag::TIMESTAMPS)
    }

    /// A step of the first row while the prompt is fed; the last prompt token's step makes the
    /// group's first choice.
    fn prompt_step(&mut self, logits: &[f32]) -> Result<(), LaneError> {
        let p = index(self.a.pos[self.row0], "position")?;
        if p == self.c.sot_index as usize {
            self.a.nsp[self.row0] = self.rules.no_speech_prob(logits);
        }
        if p + 1 < self.plen {
            self.a.pos[self.row0] += 1;
            return Ok(());
        }
        self.a.gstate[self.g][gstate::PHASE] = 1;
        let lp = self.rules.log_probs(&[], logits.to_vec());
        if self.c.mode == ctl::MODE_BEAM {
            return self.beam_apply(p, &[0.0], &[lp]);
        }
        let t = self.t();
        let rows = self.c.width as usize;
        for k in 1..rows {
            let r = self.row0 + k;
            let (dst, src) = (r * t, self.row0 * t);
            self.a.hist.copy_within(src..src + self.plen, dst);
            self.a.pos[r] = self.a.pos[self.row0];
            self.a.flags[r] = self.row_flags();
        }
        for k in 0..rows {
            self.row_decide(k, p, &lp);
        }
        self.finish_rows();
        Ok(())
    }

    /// Greedy or sampled rows after their first choice: each row decides alone.
    fn rows(&mut self, logits: &[Option<Vec<f32>>]) -> Result<(), LaneError> {
        for k in 0..self.c.width as usize {
            let r = self.row0 + k;
            if self.a.flags[r] & flag::DONE != 0 || self.a.flags[r] & flag::ACTIVE == 0 {
                continue;
            }
            let p = index(self.a.pos[r], "position")?;
            let lg = logits
                .get(r)
                .and_then(Option::as_ref)
                .ok_or_else(|| corrupt("logits"))?;
            let lp = self.rules.log_probs(&self.generated(r, p)?, lg.clone());
            self.row_decide(k, p, &lp);
        }
        self.finish_rows();
        Ok(())
    }

    /// Row `k` chooses at position `p`: the token goes to `(row, p + 1)`, unless it is the end.
    fn row_decide(&mut self, k: usize, p: usize, lp: &[f32]) {
        let (r, t) = (self.row0 + k, self.t());
        let rule = self.c.row_rule(self.lane, k);
        let d = rule.decide(lp, p + 1 - self.plen);
        self.a.score[r] += d.log_prob;
        if d.token != rule.eot {
            self.a.tok[r * t + p + 1] = i32::try_from(d.token).unwrap_or(-1);
            self.a.hist[r * t + p + 1] = i32::try_from(r).unwrap_or(-1);
            self.a.len[r] += 1;
        }
        if d.finished {
            self.a.flags[r] |= flag::DONE;
        } else {
            self.a.pos[r] += 1;
        }
    }

    fn finish_rows(&mut self) {
        let rows = self.row0..self.row0 + self.c.width as usize;
        if rows.clone().all(|r| self.a.flags[r] & flag::DONE != 0) {
            self.a.gstate[self.g][gstate::STATUS] = gstate::DONE;
        }
    }

    /// Beam rows after the first choice: every row of the group is an alive beam.
    fn beam(&mut self, logits: &[Option<Vec<f32>>]) -> Result<(), LaneError> {
        let p = index(self.a.pos[self.row0], "position")?;
        let width = self.c.width as usize;
        let mut lps = Vec::with_capacity(width);
        for r in self.row0..self.row0 + width {
            let lg = logits
                .get(r)
                .and_then(Option::as_ref)
                .ok_or_else(|| corrupt("logits"))?;
            lps.push(self.rules.log_probs(&self.generated(r, p)?, lg.clone()));
        }
        let scores = self.a.score[self.row0..self.row0 + width].to_vec();
        self.beam_apply(p, &scores, &lps)
    }

    /// `wsearch_beam_apply`: one beam step decided from the alive beams at position `p`, written
    /// to the history table, the rows and the finished store.
    fn beam_apply(&mut self, p: usize, scores: &[f32], lps: &[Vec<f32>]) -> Result<(), LaneError> {
        let (t, row0, g) = (self.t(), self.row0, self.g);
        let gs = self.a.gstate[g];
        let mut counters = BeamCounters {
            step: p + 1 - self.plen,
            finished: gs[gstate::FINISHED] as usize,
            top_beam_finished: gs[gstate::TOP_FINISHED] != 0,
        };
        let params = self.c.beam_params(self.lane);
        let BeamStep {
            finished,
            next,
            done,
        } = beam_step(&params, &mut counters, scores, lps);
        // Every alive row's history up to `p`, read before any row is rewritten.
        let snapshot: Vec<Vec<i32>> = (0..scores.len())
            .map(|b| self.a.hist[(row0 + b) * t..=(row0 + b) * t + p].to_vec())
            .collect();
        for f in &finished {
            let mut hist = snapshot.get(f.beam).ok_or_else(|| corrupt("beam"))?.clone();
            if let Some(token) = f.token {
                let r = row0 + f.slot;
                self.a.tok[r * t + p + 1] = i32::try_from(token).unwrap_or(-1);
                hist.push(i32::try_from(r).unwrap_or(-1));
            }
            let len = i32::try_from(hist.len() - self.plen).unwrap_or(i32::MAX);
            self.store_finished(f.score, len, &hist, params.length_penalty == 0.0);
        }
        let gs = &mut self.a.gstate[g];
        gs[gstate::FINISHED] = u32::try_from(counters.finished).unwrap_or(u32::MAX);
        gs[gstate::TOP_FINISHED] = u32::from(counters.top_beam_finished);
        if done {
            gs[gstate::STATUS] = gstate::DONE;
            for r in row0..row0 + params.width {
                self.a.flags[r] |= flag::DONE;
            }
            return Ok(());
        }
        let row_flags = self.row_flags();
        for (k, c) in next.iter().enumerate() {
            let r = row0 + k;
            let src = snapshot.get(c.beam).ok_or_else(|| corrupt("beam"))?;
            self.a.hist[r * t..=r * t + p].copy_from_slice(src);
            self.a.hist[r * t + p + 1] = i32::try_from(r).unwrap_or(-1);
            self.a.tok[r * t + p + 1] = i32::try_from(c.token).unwrap_or(-1);
            self.a.score[r] = c.score;
            self.a.pos[r] = i32::try_from(p + 1).unwrap_or(i32::MAX);
            self.a.len[r] = i32::try_from(p + 2 - self.plen).unwrap_or(i32::MAX);
            self.a.plen[r] = self.a.plen[row0];
            self.a.flags[r] = row_flags;
        }
        Ok(())
    }

    /// Records a finished hypothesis in the group's `F = C + W - 1` slots. They only overflow
    /// with a length penalty of 0, where the final score is the raw score: the lowest one (the
    /// latest among equals) then gives way to a better one, so the best `num_hypotheses` and their
    /// order are what an unbounded list would give.
    fn store_finished(&mut self, score: f32, len: i32, hist: &[i32], may_overflow: bool) {
        let (t, cap, g) = (self.t(), self.a.shape.finished_slots(), self.g);
        let base = g * cap;
        let stored = self.a.gstate[g][gstate::STORED] as usize;
        let slot = if stored < cap {
            self.a.gstate[g][gstate::STORED] += 1;
            stored
        } else {
            let Some(worst) = (0..cap)
                .rev()
                .min_by(|x, y| self.a.fin_score[base + x].total_cmp(&self.a.fin_score[base + y]))
            else {
                return;
            };
            if !may_overflow || score <= self.a.fin_score[base + worst] {
                return;
            }
            for k in worst..cap - 1 {
                self.a.fin_score[base + k] = self.a.fin_score[base + k + 1];
                self.a.fin_len[base + k] = self.a.fin_len[base + k + 1];
                let src = (base + k + 1) * t;
                self.a.fin_hist.copy_within(src..src + t, (base + k) * t);
            }
            cap - 1
        };
        self.a.fin_score[base + slot] = score;
        self.a.fin_len[base + slot] = len;
        let row = &mut self.a.fin_hist[(base + slot) * t..(base + slot + 1) * t];
        row.fill(-1);
        row[..hist.len()].copy_from_slice(hist);
    }
}
