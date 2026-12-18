//! `ot-parity-score/v1` documents from Rust measurements, so `scripts/bench/parity_gate.py` can gate them.

use std::collections::BTreeMap;

use serde::Serialize;

use super::{Agreement, ParityError, TokenAgreement};

/// The schema name `scripts/bench/parity_gate.py` accepts
pub(crate) const SCORE_SCHEMA: &str = "ot-parity-score/v1";

const DECIMALS: f64 = 1e6;

#[derive(Debug, Serialize)]
struct Metric {
    n: u64,
    value: Option<f64>,
}

/// A set of named measurements in the shape the Python gate reads
///
/// Output is canonical: sorted keys, floats rounded to six places, no timestamps or host paths, so
/// the same measurements give byte-identical files. A non-finite value is written as `null`, which
/// the gate refuses as an input error instead of passing it.
#[derive(Debug, Serialize)]
pub struct ScoreReport {
    aggregate: BTreeMap<String, Metric>,
    kind: String,
    schema: &'static str,
    system: String,
}

impl ScoreReport {
    /// An empty report of one kind of measurement (`whisper-bench`) for one system
    pub fn new(kind: &str, system: &str) -> Self {
        Self {
            aggregate: BTreeMap::new(),
            kind: kind.to_owned(),
            schema: SCORE_SCHEMA,
            system: system.to_owned(),
        }
    }

    /// Adds one metric with its denominator `n`; `None` (no data) is written as `null`
    ///
    /// # Errors
    ///
    /// When the name is already in the report
    pub fn metric(&mut self, name: &str, value: Option<f64>, n: u64) -> Result<(), ParityError> {
        let value = value.filter(|v| v.is_finite()).map(round);
        if self
            .aggregate
            .insert(name.to_owned(), Metric { n, value })
            .is_some()
        {
            return Err(ParityError::DuplicateMetric(name.to_owned()));
        }
        Ok(())
    }

    /// Adds `max_ulp` (when FP16), `max_scaled_excess` (when scaled), `differing_fraction`, `rel_l2` and `max_abs` of a comparison
    ///
    /// # Errors
    ///
    /// When one of those names is already in the report
    pub fn add_agreement(&mut self, agreement: &Agreement) -> Result<(), ParityError> {
        let n = agreement.n as u64;
        if let Some(ulp) = agreement.max_ulp {
            self.metric("max_ulp", Some(f64::from(ulp)), n)?;
        }
        if let Some(excess) = agreement.max_scaled_excess {
            self.metric("max_scaled_excess", Some(excess), n)?;
        }
        self.metric(
            "differing_fraction",
            Some(agreement.differing_fraction()),
            n,
        )?;
        self.metric("rel_l2", Some(agreement.rel_l2), n)?;
        self.metric("max_abs", Some(agreement.max_abs), n)
    }

    /// Adds `window_identity` and `token_edit_rate` of a token comparison
    ///
    /// # Errors
    ///
    /// When one of those names is already in the report
    pub fn add_token_agreement(&mut self, tokens: &TokenAgreement) -> Result<(), ParityError> {
        self.metric(
            "window_identity",
            Some(tokens.window_identity()),
            tokens.windows as u64,
        )?;
        self.metric(
            "token_edit_rate",
            Some(tokens.token_edit_rate()),
            tokens.reference_tokens as u64,
        )
    }

    /// The canonical JSON text, ending in a newline
    ///
    /// # Errors
    ///
    /// When serialisation fails
    pub fn to_json(&self) -> Result<String, ParityError> {
        let mut text = serde_json::to_string_pretty(self).map_err(ParityError::Json)?;
        text.push('\n');
        Ok(text)
    }
}

fn round(value: f64) -> f64 {
    (value * DECIMALS).round() / DECIMALS + 0.0
}
