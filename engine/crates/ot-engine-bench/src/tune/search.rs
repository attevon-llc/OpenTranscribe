//! The search: coordinate descent over the knobs, then confirmation of the best three.
//!
//! This follows the "quick search" of Triton's Model Analyzer (hill climbing, one parameter at a
//! time, from a starting configuration), not its brute-force grid: the grid over ten knobs is far
//! beyond a GPU-hour budget. Docs: `triton-inference-server/model_analyzer`,
//! `triton-inference-server/model_analyzer/docs/config_search.md`.
//!
//! - Each pass visits every knob and runs all of its candidate values against the incumbent.
//! - A candidate that breaks a constraint is never adopted, however fast.
//! - A candidate replaces a feasible incumbent only when its throughput gain exceeds twice the
//!   run-to-run spread, so noise cannot walk the profile around; an infeasible incumbent (a
//!   starting profile that breaks a bound) is replaced by any feasible candidate.
//! - After the descent the best three feasible cells run again at double length; the best of
//!   those, judged on the longer run, is the answer.

use std::time::{Duration, Instant};

use ot_engine_config::EngineConfig;

use super::cell::{Cell, CellCache, CellContext, CellError};
use super::constraints::{Constraints, Violation};
use super::measure::CellEvaluator;
use super::outcome::{Confirmed, Fate, Measured, Outcome, StopReason, TraceRow};
use super::space::{Knob, Setting};

/// How the search is run.
#[derive(Debug, Clone)]
pub(crate) struct Settings {
    /// Length of each run, seconds.
    pub seconds: u64,
    /// Wall-clock cap on the descent; the confirmation always runs.
    pub budget: Option<Duration>,
    /// Finalists confirmed at double length.
    pub confirm_top: usize,
    /// Most passes over the knobs.
    pub max_passes: u32,
    /// The knobs to sweep.
    pub knobs: Vec<Knob>,
}

/// Why a run produced no profile.
#[derive(Debug, thiserror::Error)]
pub(crate) enum TuneError {
    /// A cell could not be measured or stored.
    #[error(transparent)]
    Cell(#[from] CellError),
    /// `gpu.vram_budget_mb` is still `{ pending = ".." }`, so headroom cannot be judged.
    #[error("gpu.vram_budget_mb is pending in the starting configuration; resolve it first")]
    BudgetPending,
    /// No candidate, the starting one included, kept every constraint.
    #[error("no configuration kept every constraint; the starting one broke: {}", join(.0))]
    NoFeasible(Vec<Violation>),
}

fn join(violations: &[Violation]) -> String {
    violations
        .iter()
        .map(ToString::to_string)
        .collect::<Vec<_>>()
        .join("; ")
}

/// A feasible cell kept for confirmation.
struct Finalist {
    config: EngineConfig,
    throughput: f64,
}

struct Incumbent {
    config: EngineConfig,
    measured: Measured,
}

/// One candidate of a knob's line search.
struct Tried {
    row: usize,
    config: EngineConfig,
    measured: Measured,
}

/// The tuner: an evaluator, a cache, the constraints and the settings.
pub(crate) struct Tuner<'a> {
    evaluator: &'a mut dyn CellEvaluator,
    cache: CellCache,
    ctx: CellContext,
    constraints: Constraints,
    settings: Settings,
    budget_mb: u64,
    trace: Vec<TraceRow>,
    finalists: Vec<Finalist>,
}

impl std::fmt::Debug for Tuner<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Tuner")
            .field("ctx", &self.ctx)
            .field("constraints", &self.constraints)
            .field("settings", &self.settings)
            .field("budget_mb", &self.budget_mb)
            .field("trace", &self.trace.len())
            .field("finalists", &self.finalists.len())
            .finish_non_exhaustive()
    }
}

impl<'a> Tuner<'a> {
    /// A tuner over `evaluator`.
    pub(crate) fn new(
        evaluator: &'a mut dyn CellEvaluator,
        cache: CellCache,
        ctx: CellContext,
        constraints: Constraints,
        settings: Settings,
    ) -> Self {
        Self {
            evaluator,
            cache,
            ctx,
            constraints,
            settings,
            budget_mb: 0,
            trace: Vec::new(),
            finalists: Vec::new(),
        }
    }

    fn cell(&mut self, config: &EngineConfig, seconds: u64) -> Result<Cell, CellError> {
        self.cache.cell(self.evaluator, &self.ctx, config, seconds)
    }

    fn judge(&self, cell: &Cell) -> Measured {
        Measured::of(cell, &self.constraints, self.budget_mb)
    }

    /// Tune `base`.
    ///
    /// # Errors
    ///
    /// [`TuneError`] when a cell cannot be measured, the budget is pending, or nothing is
    /// feasible.
    pub(crate) fn run(mut self, base: &EngineConfig) -> Result<Outcome, TuneError> {
        let started = Instant::now();
        self.budget_mb = *base
            .gpu
            .vram_budget_mb
            .value()
            .ok_or(TuneError::BudgetPending)?;
        let cell = self.cell(base, self.settings.seconds)?;
        let base_measured = self.judge(&cell);
        self.note_start(base, &base_measured);
        let mut incumbent = Incumbent {
            config: base.clone(),
            measured: base_measured.clone(),
        };
        let (mut passes, mut stop) = (0, StopReason::PassLimit);
        for pass in 1..=self.settings.max_passes {
            let (changed, expired) = self.pass(pass, &mut incumbent, started)?;
            passes = pass;
            if expired {
                stop = StopReason::Budget;
                break;
            }
            if !changed {
                stop = StopReason::Converged;
                break;
            }
        }
        self.confirm(base_measured, &incumbent, stop, passes)
    }

    fn note_start(&mut self, base: &EngineConfig, measured: &Measured) {
        if measured.feasible() {
            self.finalists.push(Finalist {
                config: base.clone(),
                throughput: measured.throughput,
            });
        }
        self.trace.push(TraceRow {
            pass: 0,
            knob: "start".to_owned(),
            setting: String::new(),
            fate: Fate::Start,
            measured: Some(measured.clone()),
        });
    }

    /// One pass over the knobs; returns (anything adopted, budget spent).
    fn pass(
        &mut self,
        pass: u32,
        incumbent: &mut Incumbent,
        started: Instant,
    ) -> Result<(bool, bool), TuneError> {
        let mut changed = false;
        for knob in self.settings.knobs.clone() {
            if knob.get(&incumbent.config).is_none() {
                continue;
            }
            let (best, expired) = self.line(pass, knob, incumbent, started)?;
            if let Some(best) = best
                && adopts(&incumbent.measured, &best.measured)
            {
                self.trace[best.row].fate = Fate::Adopted;
                *incumbent = Incumbent {
                    config: best.config,
                    measured: best.measured,
                };
                changed = true;
            }
            if expired {
                return Ok((changed, true));
            }
        }
        Ok((changed, false))
    }

    /// Every candidate value of one knob against the incumbent; the best feasible one.
    fn line(
        &mut self,
        pass: u32,
        knob: Knob,
        incumbent: &Incumbent,
        started: Instant,
    ) -> Result<(Option<Tried>, bool), TuneError> {
        let mut best: Option<Tried> = None;
        for setting in knob.candidates(&incumbent.config) {
            if self.settings.budget.is_some_and(|b| started.elapsed() >= b) {
                return Ok((best, true));
            }
            let config = knob.with(&incumbent.config, &setting);
            if let Some(reason) = refusal(&config) {
                self.push(row(pass, knob, &setting, Fate::Skipped { reason }, None));
                continue;
            }
            let cell = self.cell(&config, self.settings.seconds)?;
            let measured = self.judge(&cell);
            let fate = if measured.feasible() {
                Fate::NotBetter
            } else {
                Fate::Infeasible
            };
            let at = self.push(row(pass, knob, &setting, fate, Some(measured.clone())));
            if !measured.feasible() {
                continue;
            }
            self.finalists.push(Finalist {
                config: config.clone(),
                throughput: measured.throughput,
            });
            if best
                .as_ref()
                .is_none_or(|b| measured.throughput > b.measured.throughput)
            {
                best = Some(Tried {
                    row: at,
                    config,
                    measured,
                });
            }
        }
        Ok((best, false))
    }

    fn push(&mut self, row: TraceRow) -> usize {
        self.trace.push(row);
        self.trace.len() - 1
    }

    /// Re-run the best finalists, and the incumbent, at double length and choose among them.
    ///
    /// The incumbent is the descent's answer, adopted past the noise gate. A finalist that only
    /// looked faster by chance at search length must not displace it, so on the longer run the
    /// same gate applies: another finalist wins only by more than twice the spread.
    fn confirm(
        mut self,
        base: Measured,
        incumbent: &Incumbent,
        stop: StopReason,
        passes: u32,
    ) -> Result<Outcome, TuneError> {
        let mut pool = std::mem::take(&mut self.finalists);
        pool.sort_by(|a, b| b.throughput.total_cmp(&a.throughput));
        pool.truncate(self.settings.confirm_top.max(1));
        if incumbent.measured.feasible() {
            pool.push(Finalist {
                config: incumbent.config.clone(),
                throughput: incumbent.measured.throughput,
            });
        }
        let mut seen = Vec::new();
        pool.retain(|f| {
            let sha = ot_engine_config::sha256(&f.config);
            let fresh = !seen.contains(&sha);
            seen.push(sha);
            fresh
        });
        if pool.is_empty() {
            return Err(TuneError::NoFeasible(base.violations));
        }
        let incumbent_sha = ot_engine_config::sha256(&incumbent.config);
        let mut finalists = Vec::new();
        for f in &pool {
            let cell = self.cell(&f.config, self.settings.seconds * 2)?;
            finalists.push((
                f.config.clone(),
                Confirmed {
                    config_sha256: ot_engine_config::sha256(&f.config),
                    search_throughput: f.throughput,
                    confirmed: self.judge(&cell),
                },
            ));
        }
        finalists.sort_by(|a, b| {
            b.1.confirmed
                .throughput
                .total_cmp(&a.1.confirmed.throughput)
        });
        let Some(mut chosen) = finalists.iter().position(|(_, c)| c.confirmed.feasible()) else {
            let broke = finalists
                .into_iter()
                .next()
                .map(|(_, c)| c.confirmed.violations)
                .unwrap_or_default();
            return Err(TuneError::NoFeasible(broke));
        };
        if let Some(held) = finalists
            .iter()
            .position(|(_, c)| c.config_sha256 == incumbent_sha && c.confirmed.feasible())
            && !adopts(&finalists[held].1.confirmed, &finalists[chosen].1.confirmed)
        {
            chosen = held;
        }
        let (best_config, best) = finalists[chosen].clone();
        Ok(Outcome {
            base,
            best_config,
            best,
            finalists: finalists.into_iter().map(|(_, c)| c).collect(),
            trace: self.trace,
            stop,
            passes,
        })
    }
}

fn row(
    pass: u32,
    knob: Knob,
    setting: &Setting,
    fate: Fate,
    measured: Option<Measured>,
) -> TraceRow {
    TraceRow {
        pass,
        knob: knob.label(),
        setting: setting.to_string(),
        fate,
        measured,
    }
}

/// Whether `candidate` (feasible) replaces `incumbent`.
fn adopts(incumbent: &Measured, candidate: &Measured) -> bool {
    if !incumbent.feasible() {
        return true;
    }
    candidate.throughput - incumbent.throughput > 2.0 * incumbent.spread.max(candidate.spread)
}

/// The loader's findings on a candidate, if it refuses it.
fn refusal(config: &EngineConfig) -> Option<String> {
    ot_engine_config::validate(config, None, &|_| "tuner candidate".to_owned())
        .err()
        .map(|issues| {
            issues
                .iter()
                .map(ToString::to_string)
                .collect::<Vec<_>>()
                .join("; ")
        })
}
