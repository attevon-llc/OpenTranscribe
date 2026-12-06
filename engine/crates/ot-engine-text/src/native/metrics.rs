//! `ot_engine_model_*` for the text models (Triton's per-model statistics, as the diarization
//! runner reports them): queue time per class, compute time, batch size, inference and
//! execution counts, and each request's outcome. `ot_engine_model_loaded` comes from the
//! registry's events (the server's metrics sink).

use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::Class;
use ot_engine_core::metrics::{
    EngineMetrics, ModelClassLabels, ModelLabel, ModelOp, ModelOpLabels, ModelOpPhaseLabels,
    ModelOutcome, ModelOutcomeLabels, ModelPhase,
};

/// What one batch did.
#[derive(Debug)]
pub(crate) struct BatchFacts<'a> {
    /// Each call's class and how long it waited in the batcher.
    pub calls: &'a [(Class, Duration)],
    /// Rows the pass ran.
    pub rows: usize,
    /// Wall time of the load wait and the pass.
    pub took: Duration,
}

/// One model's metrics; a model the core has no label for records nothing.
#[derive(Clone)]
pub(crate) struct ModelMetrics {
    metrics: Arc<EngineMetrics>,
    model: Option<ModelLabel>,
    op: ModelOp,
}

impl ModelMetrics {
    /// An encoder's metrics (`op="text_encode"`).
    pub(crate) fn new(metrics: Arc<EngineMetrics>, model: Option<ModelLabel>) -> Self {
        Self::with_op(metrics, model, ModelOp::TextEncode)
    }

    /// A model's metrics under `op`.
    pub(crate) fn with_op(
        metrics: Arc<EngineMetrics>,
        model: Option<ModelLabel>,
        op: ModelOp,
    ) -> Self {
        Self { metrics, model, op }
    }

    fn outcome(&self, outcome: ModelOutcome, n: usize) {
        if let Some(model) = self.model {
            self.metrics
                .model_request
                .get_or_create(&ModelOutcomeLabels { model, outcome })
                .inc_by(n as u64);
        }
    }

    /// A call refused by the batcher's full class.
    pub(crate) fn rejected(&self) {
        self.outcome(ModelOutcome::Rejected, 1);
    }

    /// `n` calls that failed before their pass (the model could not load).
    pub(crate) fn failed(&self, n: usize) {
        self.outcome(ModelOutcome::Failure, n);
    }

    /// One executed batch.
    pub(crate) fn batch(&self, facts: &BatchFacts<'_>, ok: bool) {
        let Some(model) = self.model else { return };
        let m = &self.metrics;
        let op = self.op;
        for &(class, queued) in facts.calls {
            m.model_queue_seconds
                .get_or_create(&ModelClassLabels { model, class })
                .observe(queued.as_secs_f64());
        }
        let ops = ModelOpLabels { model, op };
        #[expect(
            clippy::cast_precision_loss,
            reason = "a batch is at most a few thousand rows"
        )]
        m.model_batch_size
            .get_or_create(&ops)
            .observe(facts.rows as f64);
        m.model_exec_count.get_or_create(&ops).inc();
        m.model_inference_count
            .get_or_create(&ops)
            .inc_by(facts.rows as u64);
        m.model_compute_seconds
            .get_or_create(&ModelOpPhaseLabels {
                model,
                op,
                phase: ModelPhase::Infer,
            })
            .observe(facts.took.as_secs_f64());
        let outcome = if ok {
            ModelOutcome::Success
        } else {
            ModelOutcome::Failure
        };
        self.outcome(outcome, facts.calls.len());
    }
}
