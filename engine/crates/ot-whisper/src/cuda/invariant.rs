//! One cuBLASLt algorithm per product, for every row count (plan section 7.2, contract BI-1).
//!
//! cuBLASLt's heuristic picks an algorithm per full product spec, the row count `m` included, and
//! a different tile, stage count or split-K count changes the summation order of every output
//! element: the same row, computed in a batch of 2 and in a batch of 1, differs in its last bits
//! (cuBLAS "Results reproducibility" and "GEMM algorithms numerical behavior",
//! <https://docs.nvidia.com/cuda/cublas/index.html>; Thinking Machines, "Defeating Nondeterminism
//! in LLM Inference", "one kernel configuration for all shapes",
//! <https://thinkingmachines.ai/blog/defeating-nondeterminism-in-llm-inference/>). This module
//! keys a product by [`ProductKey`], which never holds `m`, and gives every row count of that key
//! the same [`MatmulAlgo`]. A fixed algorithm fixes the tile, the stages and the split-K count,
//! and with them each output element's summation order whatever `m` is.
//!
//! The algorithm of a key is, in this order:
//!
//! 1. the tune file's, when cuBLASLt accepts it at every row count of the site ([`RowSets`]);
//! 2. else the heuristic's first that is accepted at every row count, or, with a [`Tuning`], the
//!    one that costs least over the site's timing rows by more than the tuning's margin
//!    ([`choose_invariant`]).
//!
//! It is recorded in the tune file. A row count whose plan cuBLASLt rejects is a hard error:
//! another algorithm there would silently break the contract. Tuning synchronises the stream, so
//! every key must be planned before a graph capture; the lane's eager step does that, and a plan
//! for a further row count of a known key only queries the library on the host.

use std::collections::HashMap;
use std::fmt;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use cudakit::{Error, Gpu, Matmul, MatmulAlgo, MatmulPlan, Tuning};

use super::rows::{RowSets, Site};
use crate::tune::{Origin, TuneError, TuneTable};

/// Candidates the heuristic is asked for at each timing row. An algorithm is costed only when it
/// is among the top candidates of every timing row, so a short list leaves the choice to the
/// heuristic's first (measured: 8 candidates left the decoder at split-K 4 and 1.3 times the
/// per-row best, plan section 7.6 step 1).
const CANDIDATES: usize = 32;

/// A product shape without its row count: where it runs, its output and input widths, and its
/// operand and output types.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct ProductKey {
    /// Where the product runs.
    pub site: Site,
    /// Columns of `c` (`Matmul::n`).
    pub outputs: usize,
    /// The reduced dimension (`Matmul::k`).
    pub inputs: usize,
    /// cudakit's name of the operand type.
    pub operands: String,
    /// cudakit's name of the output type.
    pub output: String,
}

impl ProductKey {
    /// The key of `spec` at `site`.
    #[must_use]
    pub fn of(site: Site, spec: &Matmul) -> Self {
        Self {
            site,
            outputs: spec.n,
            inputs: spec.k,
            operands: format!("{:?}", spec.operands),
            output: format!("{:?}", spec.output),
        }
    }
}

impl fmt::Display for ProductKey {
    /// The key as the tune file writes it: `decoder/3840x1280/F16/F16`.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{}/{}x{}/{}/{}",
            self.site.name(),
            self.outputs,
            self.inputs,
            self.operands,
            self.output
        )
    }
}

/// The candidate to use: the first that every row count accepts, unless another that every row
/// count accepts costs less than that one divided by `margin`, in which case the cheapest.
///
/// `accepted[i]` says whether candidate `i` (in the heuristic's order) is accepted at every row
/// count; `cost[i]` is its total time over the timing rows, `None` when it was not timed. Without
/// a cost for the first accepted candidate nothing replaces it. Ties go to the earlier candidate.
/// `None` when no candidate is accepted.
#[must_use]
pub fn choose_invariant(accepted: &[bool], cost: &[Option<f32>], margin: f32) -> Option<usize> {
    let first = accepted.iter().position(|a| *a)?;
    let Some(base) = cost.get(first).copied().flatten() else {
        return Some(first);
    };
    let mut best = (first, base);
    for (i, c) in cost.iter().enumerate().skip(first + 1) {
        let eligible = accepted.get(i).copied().unwrap_or(false);
        match c {
            Some(c) if eligible && c * margin < base && *c < best.1 => best = (i, *c),
            _ => {}
        }
    }
    Some(best.0)
}

#[derive(Debug, Default)]
struct State {
    algos: HashMap<ProductKey, MatmulAlgo>,
    plans: HashMap<Matmul, Arc<MatmulPlan>>,
}

/// The plans of one model on one GPU: one algorithm per [`ProductKey`] (module docs).
#[derive(Debug)]
pub struct InvariantPlans {
    rows: RowSets,
    tuning: Option<Tuning>,
    table: Option<Mutex<TuneTable>>,
    state: Mutex<State>,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

fn refused(reason: String) -> Error {
    Error::Unsupported {
        context: "batch-invariant matmul plan",
        reason,
    }
}

/// `spec` at `rows` rows.
fn at(spec: Matmul, rows: usize) -> Matmul {
    let mut spec = spec;
    spec.m = rows;
    spec
}

/// Whether cuBLASLt accepts `algo` for `spec` at every one of `rows`, the extremes first (an
/// algorithm that does not fit is usually refused at one of them).
fn accepted_everywhere(gpu: &Gpu, spec: Matmul, rows: &[usize], algo: MatmulAlgo) -> bool {
    let ends = [rows.first(), rows.last()];
    ends.into_iter()
        .flatten()
        .chain(rows)
        .all(|m| gpu.matmul_plan_with(at(spec, *m), algo).is_ok())
}

impl InvariantPlans {
    /// Plans from `table` (when there is one), tuning what it lacks with `tuning` and taking the
    /// heuristic's first accepted algorithm otherwise, over `rows`.
    #[must_use]
    pub fn new(rows: RowSets, table: Option<TuneTable>, tuning: Option<Tuning>) -> Self {
        Self {
            rows,
            tuning,
            table: table.map(Mutex::new),
            state: Mutex::default(),
        }
    }

    /// The plan of `spec` at `site`: the algorithm of its [`ProductKey`] at `spec.m` rows.
    ///
    /// # Errors
    ///
    /// cudakit's error when no algorithm runs the product at every row count of its site, when
    /// the key's algorithm is not accepted at `spec.m`, or when tuning is asked for during a
    /// capture.
    pub fn plan(&self, gpu: &Gpu, site: Site, spec: Matmul) -> Result<Arc<MatmulPlan>, Error> {
        let mut state = lock(&self.state);
        if let Some(plan) = state.plans.get(&spec) {
            return Ok(Arc::clone(plan));
        }
        let key = ProductKey::of(site, &spec);
        let algo = match state.algos.get(&key) {
            Some(algo) => *algo,
            None => {
                let algo = self.resolve(gpu, &key, spec)?;
                state.algos.insert(key.clone(), algo);
                algo
            }
        };
        let plan = gpu.matmul_plan_with(spec, algo).map_err(|e| {
            refused(format!(
                "the algorithm of {key} is not accepted at {} rows: {e}",
                spec.m
            ))
        })?;
        let plan = Arc::new(plan);
        state.plans.insert(spec, Arc::clone(&plan));
        Ok(plan)
    }

    /// The algorithm `key` runs with, chosen by the module's rules.
    fn resolve(&self, gpu: &Gpu, key: &ProductKey, spec: Matmul) -> Result<MatmulAlgo, Error> {
        let mut check = self.rows.check(key.site).to_vec();
        check.push(spec.m);
        check.sort_unstable();
        check.dedup();
        let name = key.to_string();
        let mut table = self.table.as_ref().map(lock);
        let stored = table.as_ref().and_then(|t| t.get(&name));
        if let Some(algo) = stored.filter(|a| accepted_everywhere(gpu, spec, &check, *a)) {
            return Ok(algo);
        }
        let timing = match self.rows.timing(key.site) {
            [] => vec![spec.m],
            rows => rows.to_vec(),
        };
        let limit = CANDIDATES;
        let mut candidates: Vec<MatmulAlgo> = Vec::new();
        for m in timing.iter().chain(check.first()).chain(check.last()) {
            for c in gpu.matmul_candidates(at(spec, *m), limit)? {
                if !candidates.contains(&c.algo) {
                    candidates.push(c.algo);
                }
            }
        }
        let accepted: Vec<bool> = candidates
            .iter()
            .map(|a| accepted_everywhere(gpu, spec, &check, *a))
            .collect();
        let cost = match &self.tuning {
            Some(tuning) => costs(
                gpu,
                spec,
                &timing,
                &tuning.with_candidates(CANDIDATES),
                &candidates,
            )?,
            None => vec![None; candidates.len()],
        };
        let margin = self.tuning.map_or(1.0, |t| t.margin);
        let chosen = choose_invariant(&accepted, &cost, margin).ok_or_else(|| {
            refused(format!(
                "no cuBLASLt algorithm among {} candidates runs {name} at all of {} row counts \
                 ({}..={})",
                candidates.len(),
                check.len(),
                check.first().copied().unwrap_or(0),
                check.last().copied().unwrap_or(0)
            ))
        })?;
        let algo = candidates[chosen];
        if let Some(table) = table.as_mut() {
            table.record(name, algo);
        }
        Ok(algo)
    }

    /// Plans built so far.
    #[must_use]
    pub fn len(&self) -> usize {
        lock(&self.state).plans.len()
    }

    /// Whether no plan is built.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// How the tune file was found, when there is one.
    #[must_use]
    pub fn origin(&self) -> Option<Origin> {
        self.table.as_ref().map(|t| lock(t).origin().clone())
    }

    /// Writes the tune file when an algorithm was chosen since it was opened; whether it wrote.
    ///
    /// # Errors
    ///
    /// [`TuneError`] when the file cannot be written.
    pub fn save(&self) -> Result<bool, TuneError> {
        match &self.table {
            Some(t) => lock(t).save(),
            None => Ok(false),
        }
    }
}

/// Each candidate's total milliseconds over `timing` rows, `None` when the heuristic's top
/// candidates at some timing row did not include it or it failed to launch there.
fn costs(
    gpu: &Gpu,
    spec: Matmul,
    timing: &[usize],
    tuning: &Tuning,
    candidates: &[MatmulAlgo],
) -> Result<Vec<Option<f32>>, Error> {
    let mut total: Vec<Option<f32>> = vec![Some(0.0); candidates.len()];
    for m in timing {
        let (_, report) = gpu.tune_matmul(at(spec, *m), tuning)?;
        for (i, algo) in candidates.iter().enumerate() {
            let ms = report
                .timings
                .iter()
                .find(|t| t.candidate.algo == *algo)
                .and_then(|t| t.ms);
            total[i] = total[i].zip(ms).map(|(a, b)| a + b);
        }
    }
    Ok(total)
}

#[cfg(test)]
mod tests {
    use cudakit::{Matmul, Operands, Output};

    use super::{ProductKey, choose_invariant};
    use crate::cuda::rows::Site;

    #[test]
    fn the_first_algorithm_every_row_count_accepts_is_the_default() {
        let accepted = [false, true, true];
        assert_eq!(choose_invariant(&accepted, &[None; 3], 1.05), Some(1));
    }

    #[test]
    fn an_algorithm_missing_at_any_row_count_never_wins() {
        // Candidate 0 is much faster but is refused at one row count.
        let cost = [Some(1.0), Some(10.0)];
        assert_eq!(choose_invariant(&[false, true], &cost, 1.05), Some(1));
    }

    #[test]
    fn a_faster_algorithm_replaces_the_default_only_beyond_the_margin() {
        let accepted = [true, true, true];
        // 4.9 percent faster than the default: noise, not a reason to move.
        let near = [Some(10.0), Some(9.55), Some(9.6)];
        assert_eq!(choose_invariant(&accepted, &near, 1.05), Some(0));
        // 10 percent and 20 percent faster: the cheapest.
        let clear = [Some(10.0), Some(9.0), Some(8.0)];
        assert_eq!(choose_invariant(&accepted, &clear, 1.05), Some(2));
    }

    #[test]
    fn equal_costs_keep_the_earlier_candidate() {
        let cost = [Some(10.0), Some(5.0), Some(5.0)];
        assert_eq!(choose_invariant(&[true; 3], &cost, 1.05), Some(1));
    }

    #[test]
    fn an_untimed_default_is_kept() {
        let cost = [None, Some(1.0)];
        assert_eq!(choose_invariant(&[true, true], &cost, 1.05), Some(0));
    }

    #[test]
    fn no_accepted_algorithm_is_no_choice() {
        assert_eq!(choose_invariant(&[false, false], &[None, None], 1.05), None);
        assert_eq!(choose_invariant(&[], &[], 1.05), None);
    }

    #[test]
    fn a_key_ignores_rows_and_names_the_product() {
        let spec = |rows| Matmul::linear(rows, 3840, 1280, Operands::F16).with_output(Output::F16);
        let (a, b) = (
            ProductKey::of(Site::Decoder, &spec(5)),
            ProductKey::of(Site::Decoder, &spec(40)),
        );
        assert_eq!(a, b);
        assert_eq!(a.to_string(), "decoder/3840x1280/F16/F16");
        assert_ne!(a, ProductKey::of(Site::Encoder, &spec(5)));
        let wide = Matmul::linear(5, 51866, 1280, Operands::F16).with_output(Output::F32);
        assert_eq!(
            ProductKey::of(Site::Logits, &wide).to_string(),
            "logits/51866x1280/F16/F32"
        );
    }
}
