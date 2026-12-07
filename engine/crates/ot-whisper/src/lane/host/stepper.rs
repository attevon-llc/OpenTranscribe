//! The decoder step of the host lane: what `wdec_*` computes for one row, with self-attention
//! read through the history table.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, PoisonError};

use sha2::{Digest, Sha256};

use crate::lane::LaneError;
use crate::reference::model::{CrossKv, DecoderCache, HostModel, StepOutput};

/// One row's decoder step, for the host lane.
pub trait RowStepper {
    /// A window's encoder state (its K/V slot).
    type Window;

    /// Encodes one window.
    ///
    /// # Errors
    ///
    /// [`LaneError::Model`] for features of the wrong shape.
    fn encode(&mut self, features: &[f32]) -> Result<Self::Window, LaneError>;

    /// Mel bins the encoder takes, for windows of PCM the lane featurises itself; `None` from a
    /// stepper that reads no audio.
    fn mel_bins(&self) -> Option<usize> {
        None
    }

    /// The logits after `token` at position `pos = hist.len() - 1` of lane row `row`, whose
    /// positions `j < pos` are held by rows `hist[j]` (`hist[pos] == row`). Stores the row's
    /// keys and values at `(row, pos)`, the slot `wdec_kv_write` writes.
    ///
    /// # Errors
    ///
    /// [`LaneError::Model`] for a token outside the vocabulary, [`LaneError::Device`] for a
    /// history entry outside the lane.
    fn step(
        &mut self,
        window: &Self::Window,
        row: usize,
        token: u32,
        hist: &[i32],
    ) -> Result<Vec<f32>, LaneError>;

    /// [`Self::step`], with each decoder layer's cross-attention probabilities,
    /// `[layers][heads × frames]`, for a row whose alignment heads are captured.
    ///
    /// # Errors
    ///
    /// As [`Self::step`]; [`LaneError::Device`] from a stepper that cannot capture.
    fn step_capture(
        &mut self,
        window: &Self::Window,
        row: usize,
        token: u32,
        hist: &[i32],
    ) -> Result<(Vec<f32>, Vec<Vec<f32>>), LaneError> {
        let _ = (window, row, token, hist);
        Err(LaneError::Device(
            "this stepper does not capture cross-attention".into(),
        ))
    }

    /// One step of every row in `rows`, results in order: what the lane calls once per step.
    /// The default steps the rows one at a time through [`Self::step`] and
    /// [`Self::step_capture`]; a stepper that batches rows into one product overrides it, and
    /// must give each row the result it would get alone.
    ///
    /// # Errors
    ///
    /// The first row's error, as [`Self::step`].
    fn step_rows(&mut self, rows: &[RowStep<'_, Self::Window>]) -> Result<Vec<RowOut>, LaneError> {
        rows.iter()
            .map(|r| {
                Ok(if r.capture {
                    let (logits, cross) = self.step_capture(r.window, r.row, r.token, r.hist)?;
                    RowOut {
                        logits,
                        cross: Some(cross),
                    }
                } else {
                    RowOut {
                        logits: self.step(r.window, r.row, r.token, r.hist)?,
                        cross: None,
                    }
                })
            })
            .collect()
    }
}

/// One row of a step: the arguments of [`RowStepper::step`], and whether its cross-attention is
/// captured.
#[derive(Debug)]
pub struct RowStep<'a, W> {
    /// The row's window.
    pub window: &'a W,
    /// The lane row.
    pub row: usize,
    /// The token fed at the row's position.
    pub token: u32,
    /// The rows holding positions `0..=pos` (`hist[pos] == row`).
    pub hist: &'a [i32],
    /// Whether the cross-attention probabilities are returned.
    pub capture: bool,
}

/// What one row's step gives back.
#[derive(Debug, Clone, PartialEq)]
pub struct RowOut {
    /// Logits over the vocabulary.
    pub logits: Vec<f32>,
    /// For a captured row, each decoder layer's cross-attention probabilities,
    /// `[layers][heads × frames]`.
    pub cross: Option<Vec<Vec<f32>>>,
}

/// Encoder outputs by the sha256 of their features, shared by host lanes that decode the same
/// windows (the bench's determinism leg, the tests): the host encoder is the slow part.
#[derive(Debug, Default)]
pub struct EncodeMemo(Mutex<HashMap<[u8; 32], Arc<CrossKv>>>);

impl EncodeMemo {
    fn get_or(
        &self,
        features: &[f32],
        encode: impl FnOnce() -> Result<CrossKv, LaneError>,
    ) -> Result<Arc<CrossKv>, LaneError> {
        let mut hasher = Sha256::new();
        for x in features {
            hasher.update(x.to_le_bytes());
        }
        let key: [u8; 32] = hasher.finalize().into();
        let lock = || self.0.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(hit) = lock().get(&key) {
            return Ok(Arc::clone(hit));
        }
        let value = Arc::new(encode()?);
        lock().insert(key, Arc::clone(&value));
        Ok(value)
    }
}

/// The FP32 host model as a [`RowStepper`]: a KV cache of `rows × positions` slots per layer,
/// gathered through the history table at every step.
#[derive(Debug)]
pub struct ModelStepper<'m> {
    model: &'m HostModel,
    positions: usize,
    rows: usize,
    k: Vec<f32>,
    v: Vec<f32>,
    memo: Option<Arc<EncodeMemo>>,
}

impl<'m> ModelStepper<'m> {
    /// A stepper for a lane of `rows` rows of `positions` positions.
    #[must_use]
    pub fn new(model: &'m HostModel, rows: usize, positions: usize) -> Self {
        let dims = model.dims();
        let len = dims.decoder_layers * rows * positions * dims.d_model;
        Self {
            model,
            positions,
            rows,
            k: vec![0.0; len],
            v: vec![0.0; len],
            memo: None,
        }
    }

    /// Shares encoder outputs through `memo`.
    #[must_use]
    pub fn with_memo(mut self, memo: Arc<EncodeMemo>) -> Self {
        self.memo = Some(memo);
        self
    }

    fn at(&self, layer: usize, row: usize, pos: usize) -> std::ops::Range<usize> {
        let d = self.model.dims().d_model;
        let start = ((layer * self.rows + row) * self.positions + pos) * d;
        start..start + d
    }
}

impl RowStepper for ModelStepper<'_> {
    type Window = Arc<CrossKv>;

    fn mel_bins(&self) -> Option<usize> {
        Some(self.model.dims().num_mel_bins)
    }

    fn encode(&mut self, features: &[f32]) -> Result<Self::Window, LaneError> {
        let model = self.model;
        let encode =
            || -> Result<CrossKv, LaneError> { Ok(model.cross_kv(&model.encode(features, None)?)) };
        match &self.memo {
            Some(memo) => memo.get_or(features, encode),
            None => encode().map(Arc::new),
        }
    }

    fn step(
        &mut self,
        window: &Self::Window,
        row: usize,
        token: u32,
        hist: &[i32],
    ) -> Result<Vec<f32>, LaneError> {
        Ok(self.step_output(window, row, token, hist)?.logits)
    }

    fn step_capture(
        &mut self,
        window: &Self::Window,
        row: usize,
        token: u32,
        hist: &[i32],
    ) -> Result<(Vec<f32>, Vec<Vec<f32>>), LaneError> {
        let out = self.step_output(window, row, token, hist)?;
        Ok((out.logits, out.cross_probs))
    }
}

impl ModelStepper<'_> {
    /// The host model's whole step output for one row.
    fn step_output(
        &mut self,
        window: &CrossKv,
        row: usize,
        token: u32,
        hist: &[i32],
    ) -> Result<StepOutput, LaneError> {
        let pos = hist.len().saturating_sub(1);
        let layers = self.model.dims().decoder_layers;
        let d = self.model.dims().d_model;
        if row >= self.rows || pos >= self.positions {
            return Err(LaneError::Device(format!(
                "slot ({row}, {pos}) outside the lane"
            )));
        }
        let (mut k, mut v) = (vec![Vec::new(); layers], vec![Vec::new(); layers]);
        for (j, src) in hist.iter().take(pos).enumerate() {
            let src = usize::try_from(*src)
                .ok()
                .filter(|r| *r < self.rows)
                .ok_or_else(|| LaneError::Device(format!("history entry {src} at {j}")))?;
            for l in 0..layers {
                k[l].extend_from_slice(&self.k[self.at(l, src, j)]);
                v[l].extend_from_slice(&self.v[self.at(l, src, j)]);
            }
        }
        let mut cache = DecoderCache::from_layers(k, v, pos);
        let out = self.model.step(&mut cache, window, token)?;
        for l in 0..layers {
            let (nk, nv) = cache.position(l, pos, d);
            let at = self.at(l, row, pos);
            self.k[at.clone()].copy_from_slice(nk);
            self.v[at].copy_from_slice(nv);
        }
        Ok(out)
    }
}
