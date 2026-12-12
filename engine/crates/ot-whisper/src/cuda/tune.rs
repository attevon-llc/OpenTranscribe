//! Product plans with persisted algorithms, one per full product spec ([`crate::tune`]).
//!
//! Each row count of a product is planned on its own, so two row counts of one product can run
//! different algorithms and differ in their last bits. A model whose result must not depend on
//! its batch uses [`super::invariant::InvariantPlans`] instead; this is for the models that need
//! not (the encoders of `ot-encoder`).
//!
//! A product seen for the first time takes the stored algorithm of the tune file when cuBLASLt
//! accepts it (`Gpu::matmul_plan_with` checks it); otherwise it is tuned by timing
//! (`Gpu::tune_matmul`) when a [`Tuning`] is set, or takes the heuristic's first, and the choice
//! is recorded. [`TunedPlans::save`] writes the file once the model has run every product (the
//! load's eager run). Tuning synchronises the stream, so every product must be planned before a
//! graph capture, which the lane's eager step before each capture does (cudakit guide sections
//! 5 and 6).

use std::collections::HashSet;
use std::sync::{Arc, Mutex, PoisonError};

use cudakit::{Gpu, Matmul, MatmulAlgo, MatmulCache, MatmulPlan, Tuning};

use super::gemm::without_bias;
use crate::tune::{Origin, TuneError, TuneTable};

/// The tune file's algorithm of `spec`, else that of the product with its bias out of the
/// epilogue: the algorithm it ran with when its bias was written into the output first, so the
/// bits stay the ones the file's tuning produced (see `super::gemm`).
fn stored_algo(table: &TuneTable, spec: &Matmul) -> Option<MatmulAlgo> {
    table.get(&format!("{spec:?}")).or_else(|| {
        let before = spec.with_epilogue(without_bias(spec.epilogue)?);
        table.get(&format!("{before:?}"))
    })
}

/// Plans of one model on one GPU, with or without a tune file.
#[derive(Debug)]
pub struct TunedPlans {
    cache: MatmulCache,
    tuning: Option<Tuning>,
    table: Option<Mutex<TuneTable>>,
    resolved: Mutex<HashSet<Matmul>>,
}

impl TunedPlans {
    /// Plans with the heuristic's first algorithm and no file: what a process without a models
    /// volume runs.
    #[must_use]
    pub fn heuristic() -> Self {
        Self {
            cache: MatmulCache::new(None),
            tuning: None,
            table: None,
            resolved: Mutex::default(),
        }
    }

    /// Plans from `table`, tuning what it lacks with `tuning` (or taking the heuristic's first
    /// with `None`) and recording the choice.
    #[must_use]
    pub fn persisted(table: TuneTable, tuning: Option<Tuning>) -> Self {
        Self {
            cache: MatmulCache::new(None),
            tuning,
            table: Some(Mutex::new(table)),
            resolved: Mutex::default(),
        }
    }

    /// The plan of `spec` (module docs).
    ///
    /// # Errors
    ///
    /// cudakit's error when no algorithm runs the product, or tuning is asked for during a
    /// capture.
    pub fn plan(&self, gpu: &Gpu, spec: Matmul) -> Result<Arc<MatmulPlan>, cudakit::Error> {
        let mut resolved = self.resolved.lock().unwrap_or_else(PoisonError::into_inner);
        if resolved.contains(&spec) {
            return self.cache.plan(gpu, spec);
        }
        let mut table = self
            .table
            .as_ref()
            .map(|t| t.lock().unwrap_or_else(PoisonError::into_inner));
        let stored = table
            .as_ref()
            .and_then(|t| stored_algo(t, &spec))
            .and_then(|algo| gpu.matmul_plan_with(spec, algo).ok());
        let plan = match stored {
            Some(plan) => plan,
            None => {
                let plan = match &self.tuning {
                    Some(tuning) => gpu.tune_matmul(spec, tuning)?.0,
                    None => gpu.matmul_plan(spec)?,
                };
                if let Some(table) = table.as_mut() {
                    table.record(format!("{spec:?}"), plan.algo());
                }
                plan
            }
        };
        let plan = self.cache.insert(gpu, plan)?;
        resolved.insert(spec);
        Ok(plan)
    }

    /// Products planned so far.
    #[must_use]
    pub fn len(&self) -> usize {
        self.cache.len()
    }

    /// Whether no product is planned.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.cache.is_empty()
    }

    /// How the tune file was found, when there is one.
    #[must_use]
    pub fn origin(&self) -> Option<Origin> {
        self.table.as_ref().map(|t| {
            t.lock()
                .unwrap_or_else(PoisonError::into_inner)
                .origin()
                .clone()
        })
    }

    /// Writes the tune file when a product was tuned since it was opened; whether it wrote.
    ///
    /// # Errors
    ///
    /// [`TuneError`] when the file cannot be written.
    pub fn save(&self) -> Result<bool, TuneError> {
        match &self.table {
            Some(t) => t.lock().unwrap_or_else(PoisonError::into_inner).save(),
            None => Ok(false),
        }
    }
}

#[cfg(test)]
mod tests {
    use cudakit::{Epilogue, Matmul, MatmulAlgo, Operands, Output};

    use super::stored_algo;
    use crate::tune::{TuneKey, TuneTable};

    fn table(dir: &std::path::Path) -> TuneTable {
        TuneTable::open(
            dir,
            TuneKey {
                device: "d".to_owned(),
                cublaslt_version: 1,
                model: "m".to_owned(),
            },
        )
    }

    #[test]
    fn a_bias_product_inherits_the_algorithm_it_ran_with_before_the_epilogue() {
        let dir = tempfile::tempdir().unwrap();
        let mut table = table(dir.path());
        let plain = Matmul::linear(40, 768, 768, Operands::F16)
            .with_output(Output::F16)
            .with_epilogue(Epilogue::Relu);
        let with = plain.with_epilogue(Epilogue::ReluBias);
        table.record(format!("{plain:?}"), MatmulAlgo([2; 8]));
        assert_eq!(stored_algo(&table, &with), Some(MatmulAlgo([2; 8])));
        table.record(format!("{with:?}"), MatmulAlgo([7; 8]));
        assert_eq!(stored_algo(&table, &with), Some(MatmulAlgo([7; 8])));
        // A product with no bias has nothing to inherit from.
        let none = Matmul::linear(40, 768, 768, Operands::F16).with_output(Output::F16);
        assert_eq!(stored_algo(&table, &none), None);
    }
}
