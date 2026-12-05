//! A host image of the lane state the search kernels run on: what the search leg admits,
//! uploads, reads back and turns into hypotheses. It follows LN-C2's admission (plan section
//! 5.0): a group's prompt in its first row, `hist` pointing at that row, `ctl` from the
//! validated search, every counter zero.

use super::LegError;
use crate::kernels::search::{SearchGeometry, record};
use crate::lane::state::flag;
use crate::reference::search::{BeamParams, Strategy, WindowSearch, prompt_layout};
use crate::search::{Hypothesis, best_first, final_score, step_limit};

/// Every lane buffer the search kernels touch, on the host.
#[derive(Debug, Clone, PartialEq)]
pub struct LaneImage {
    /// The geometry it was built for.
    pub geo: SearchGeometry,
    /// `[R][T]`.
    pub tok: Vec<i32>,
    /// `[R][T]`.
    pub hist: Vec<i32>,
    /// `[R]`.
    pub pos: Vec<i32>,
    /// `[R]`.
    pub plen: Vec<i32>,
    /// `[R]`.
    pub flags: Vec<u32>,
    /// `[R]`.
    pub score: Vec<f32>,
    /// `[R]`.
    pub len: Vec<i32>,
    /// `[R]`.
    pub nsp: Vec<f32>,
    /// `[G][ctl_words]`.
    pub ctl: Vec<u32>,
    /// `[G][gstate_words]`.
    pub gstate: Vec<u32>,
    /// `[G][F]`.
    pub fin_score: Vec<f32>,
    /// `[G][F]`.
    pub fin_len: Vec<i32>,
    /// `[G][F][T]`.
    pub fin_hist: Vec<i32>,
}

fn oracle(reason: String) -> LegError {
    LegError::Oracle {
        path: "search leg".into(),
        reason,
    }
}

fn word(value: usize) -> u32 {
    u32::try_from(value).unwrap_or(u32::MAX)
}

impl LaneImage {
    /// A lane with every row cleared.
    #[must_use]
    pub fn new(geo: SearchGeometry) -> Self {
        let (r, g, t, f) = (geo.rows(), geo.groups, geo.positions, geo.finished_slots);
        Self {
            geo,
            tok: vec![0; r * t],
            hist: vec![-1; r * t],
            pos: vec![0; r],
            plen: vec![0; r],
            flags: vec![0; r],
            score: vec![0.0; r],
            len: vec![0; r],
            nsp: vec![0.0; r],
            ctl: vec![0; g * geo.ctl_words],
            gstate: vec![0; g * geo.gstate_words],
            fin_score: vec![0.0; g * f],
            fin_len: vec![0; g * f],
            fin_hist: vec![-1; g * f * t],
        }
    }

    /// Admits a window into group `g`: its prompt, flags and `ctl` record.
    ///
    /// # Errors
    ///
    /// [`LegError::Oracle`] for a search the lane cannot hold (a prompt past `T`, more rows
    /// than `W`, more finished candidates than the store).
    pub fn admit(
        &mut self,
        g: usize,
        prompt: &[u32],
        search: &WindowSearch,
    ) -> Result<(), LegError> {
        let (t, w) = (self.geo.positions, self.geo.width);
        let layout = prompt_layout(prompt, &search.rules).map_err(|e| oracle(e.to_string()))?;
        let limit =
            step_limit(prompt.len(), search.max_new_tokens).map_err(|e| oracle(e.to_string()))?;
        let (mode, rows, candidates, num_hypotheses) = match search.strategy {
            Strategy::Beam { width, patience } if width > 1 => {
                let c = BeamParams::max_candidates(width, patience);
                (record::ctl::MODE_BEAM, width, c, search.num_hypotheses)
            }
            Strategy::Beam { .. } => (record::ctl::MODE_GREEDY, 1, 1, 1),
            Strategy::Sample { best_of, .. } => (record::ctl::MODE_SAMPLE, best_of, 1, best_of),
        };
        if prompt.len() > t || rows > w || candidates + w > self.geo.finished_slots + 1 {
            return Err(oracle(format!(
                "a window of {rows} rows does not fit the lane"
            )));
        }
        let row0 = g * w;
        for (j, token) in prompt.iter().enumerate() {
            self.tok[row0 * t + j] = i32::try_from(*token).unwrap_or(-1);
            self.hist[row0 * t + j] = i32::try_from(row0).unwrap_or(-1);
        }
        self.plen[row0] = i32::try_from(prompt.len()).unwrap_or(i32::MAX);
        self.flags[row0] = flag::ACTIVE
            | if layout.timestamps {
                flag::TIMESTAMPS
            } else {
                0
            };
        let c = &mut self.ctl[g * self.geo.ctl_words..(g + 1) * self.geo.ctl_words];
        c[record::ctl::WIDTH] = word(rows);
        c[record::ctl::REPETITION_PENALTY] = search.rules.repetition_penalty.to_bits();
        c[record::ctl::MAX_LENGTH] = word(limit);
        c[record::ctl::LENGTH_PENALTY] = search.length_penalty.to_bits();
        c[record::ctl::CANDIDATES] = word(candidates);
        c[record::ctl::NUM_HYPOTHESES] = word(num_hypotheses);
        c[record::ctl::SOT_INDEX] = word(layout.sot_index);
        c[record::ctl::MAX_INITIAL_TIMESTAMP] = search.max_initial_timestamp_index;
        c[record::ctl::MODE] = mode;
        if let Strategy::Sample {
            temperature,
            seed,
            window,
            ..
        } = search.strategy
        {
            c[record::ctl::TEMPERATURE] = temperature.to_bits();
            c[record::ctl::SEED_LO] = word(usize::try_from(seed & 0xFFFF_FFFF).unwrap_or(0));
            c[record::ctl::SEED_HI] = word(usize::try_from(seed >> 32).unwrap_or(0));
            c[record::ctl::WINDOW] = window;
        }
        Ok(())
    }

    /// Whether group `g` has finished.
    #[must_use]
    pub fn done(&self, g: usize) -> bool {
        self.gstate[g * self.geo.gstate_words + record::gstate::STATUS] == record::gstate::DONE
    }

    /// The rows of group `g` the next step reads logits for, each with the token it is fed.
    #[must_use]
    pub fn fed(&self, g: usize) -> Vec<(usize, u32)> {
        let (t, w) = (self.geo.positions, self.geo.width);
        let row0 = g * w;
        let phase = self.gstate[g * self.geo.gstate_words + record::gstate::PHASE];
        let rows = if phase == 0 {
            row0..row0 + 1
        } else {
            row0..row0 + w
        };
        rows.filter(|r| self.flags[*r] & flag::ACTIVE != 0 && self.flags[*r] & flag::DONE == 0)
            .filter_map(|r| {
                let p = usize::try_from(self.pos[r]).ok()?;
                Some((r, u32::try_from(*self.tok.get(r * t + p)?).ok()?))
            })
            .collect()
    }

    /// The tokens at positions `from .. from + len` of a hypothesis whose history row is `hist`.
    fn walk(&self, hist: &[i32], from: usize, len: usize) -> Option<Vec<u32>> {
        let t = self.geo.positions;
        (from..from + len)
            .map(|j| {
                let row = usize::try_from(*hist.get(j)?).ok()?;
                u32::try_from(*self.tok.get(row * t + j)?).ok()
            })
            .collect()
    }

    /// Group `g`'s hypotheses, best first, as the reference returns them; `None` for a history
    /// that does not walk (a corrupt state).
    #[must_use]
    pub fn hypotheses(&self, g: usize, search: &WindowSearch) -> Option<Vec<Hypothesis>> {
        let (t, w, f) = (self.geo.positions, self.geo.width, self.geo.finished_slots);
        let row0 = g * w;
        let plen = usize::try_from(self.plen[row0]).ok()?;
        let lp = search.length_penalty;
        let c = &self.ctl[g * self.geo.ctl_words..(g + 1) * self.geo.ctl_words];
        let mut out = Vec::new();
        if c[record::ctl::MODE] == record::ctl::MODE_BEAM {
            let stored = self.gstate[g * self.geo.gstate_words + record::gstate::STORED] as usize;
            for slot in g * f..g * f + stored.min(f) {
                let len = usize::try_from(self.fin_len[slot]).ok()?;
                let tokens = self.walk(&self.fin_hist[slot * t..(slot + 1) * t], plen, len)?;
                out.push(Hypothesis {
                    score: final_score(self.fin_score[slot], len, lp),
                    tokens,
                });
            }
            return Some(best_first(out, c[record::ctl::NUM_HYPOTHESES] as usize));
        }
        for r in row0..row0 + c[record::ctl::WIDTH] as usize {
            let len = usize::try_from(self.len[r]).ok()?;
            let tokens = self.walk(&self.hist[r * t..(r + 1) * t], plen, len)?;
            out.push(Hypothesis {
                score: final_score(self.score[r], len, lp),
                tokens,
            });
        }
        let count = out.len();
        Some(best_first(out, count))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::reference::search::{Arithmetic, LogitRules};
    use crate::vocab::SpecialTokens;

    fn geo() -> SearchGeometry {
        SearchGeometry {
            groups: 2,
            width: 2,
            positions: 8,
            vocab: 40,
            ctl_words: 16,
            gstate_words: 8,
            finished_slots: 3,
        }
    }

    fn search(strategy: Strategy) -> WindowSearch {
        let special = SpecialTokens::new(10, 11, 12, 13, 40).unwrap();
        WindowSearch {
            rules: LogitRules {
                special,
                suppress: Vec::new(),
                suppress_begin: Vec::new(),
                repetition_penalty: 1.0,
                no_repeat_ngram_size: 0,
                timestamps: None,
                arithmetic: Arithmetic::F32,
            },
            strategy,
            length_penalty: 1.0,
            max_new_tokens: Some(4),
            max_initial_timestamp_index: 50,
            num_hypotheses: 1,
        }
    }

    #[test]
    fn admission_feeds_the_prompt_to_the_first_row_and_reads_hypotheses_through_hist() {
        let mut image = LaneImage::new(geo());
        let beam = search(Strategy::Beam {
            width: 2,
            patience: 1.0,
        });
        image.admit(1, &[11, 13], &beam).unwrap();
        assert_eq!(image.fed(1), [(2, 11)]);
        assert_eq!(image.flags[2], flag::ACTIVE);
        assert_eq!(image.ctl[16 + record::ctl::MODE], record::ctl::MODE_BEAM);
        let limit = step_limit(2, Some(4)).unwrap();
        assert_eq!(image.ctl[16 + record::ctl::MAX_LENGTH] as usize, limit);
        // A finished hypothesis of two tokens: position 2 from row 3, position 3 from row 2.
        image.tok[3 * 8 + 2] = 5;
        image.tok[2 * 8 + 3] = 6;
        image.fin_hist[3 * 8..4 * 8].copy_from_slice(&[2, 2, 3, 2, -1, -1, -1, -1]);
        image.fin_len[3] = 2;
        image.fin_score[3] = -1.0;
        image.gstate[8 + record::gstate::STORED] = 1;
        let got = image.hypotheses(1, &beam).unwrap();
        assert_eq!(
            got,
            [Hypothesis {
                tokens: vec![5, 6],
                score: -0.5
            }]
        );
        let too_wide = search(Strategy::Beam {
            width: 3,
            patience: 1.0,
        });
        assert!(image.admit(0, &[11], &too_wide).is_err());
    }
}
