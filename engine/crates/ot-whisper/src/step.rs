//! The step API: what a Whisper model gives the bench and the engine, on whatever device.
//!
//! [`WindowDecoder`] decodes a batch of windows, each its features and its prompt token ids
//! (ids, never text). The FP32 host reference implements it now, so the bench and the
//! tests run the whole path on a CPU; the device model (encoder graphs per batch class, K/V
//! slots, a step graph over a fixed set of `W = 1` rows) implements the same trait once the
//! encoder and decoder kernels land, and `ot-whisper-bench stages` and
//! `transcribe` take either. The decode lane serves the same trait with refill and beams.

use crate::reference::model::{HostDecoder, HostModel, ModelError};
use crate::reference::search::{WindowResult, WindowSearch, decode_window};
use crate::search::DecodeError;

/// One window to decode.
#[derive(Debug, Clone, Copy)]
pub struct WindowInput<'a> {
    /// Log-mel features `[num_mel_bins][frames]`, mel-major.
    pub features: &'a [f32],
    /// Prompt token ids, from `<|startofprev|>` or `<|startoftranscript|>` to the last task token,
    /// then any text prefix the decode continues after.
    pub prompt: &'a [u32],
}

/// A failed decode.
#[derive(Debug, thiserror::Error)]
pub enum StepError {
    /// The model could not run the input.
    #[error(transparent)]
    Model(#[from] ModelError),
    /// The search options or the prompt are not accepted.
    #[error(transparent)]
    Decode(#[from] DecodeError),
}

/// Decodes windows with one search configuration.
pub trait WindowDecoder {
    /// Decodes every window; results are in input order.
    ///
    /// # Errors
    ///
    /// [`StepError`] for the first window that fails; no partial result is returned.
    fn decode(
        &mut self,
        windows: &[WindowInput<'_>],
        search: &WindowSearch,
    ) -> Result<Vec<WindowResult>, StepError>;
}

impl WindowDecoder for &HostModel {
    fn decode(
        &mut self,
        windows: &[WindowInput<'_>],
        search: &WindowSearch,
    ) -> Result<Vec<WindowResult>, StepError> {
        windows
            .iter()
            .map(|window| {
                let enc_out = self.encode(window.features, None)?;
                let mut decoder = HostDecoder::new(self, &enc_out);
                let result = decode_window(&mut decoder, window.prompt, search)?;
                match decoder.take_error() {
                    Some(error) => Err(error.into()),
                    None => Ok(result),
                }
            })
            .collect()
    }
}
