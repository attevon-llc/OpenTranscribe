//! [`DeviceAligner`]: the alignment replay's buffers on the device and its post-processing
//! (5.0 and 5.9).
//!
//! The capture buffers live here, outside [`super::state::LaneBuffers`]:
//! `align` `[A][T][capture heads][pitch]` FP16, written by `wdec_cross_pv` for rows flagged
//! `CAPTURE`, and `tprob` `[R][T]` FP32, written by `wsearch_token_prob` for rows flagged
//! `FORCED`; `aslot` maps each decoder `(layer, head)` to its capture head. When a replay row is
//! done, [`DeviceAligner::read`] runs `walign_norm` and `walign_post` over that row's capture and
//! copies home the `[rows][frames]` FP16 matrix and the text tokens' probabilities: that is all a
//! window's alignment moves off the device, `rows × frames × 2 + text × 4` bytes
//! ([`AlignMatrix::d2h_bytes`]).
//!
//! Each of those copies goes through a page-locked buffer of its own ([`super::staging`]).
//!
//! A row that captured while it decoded ([`crate::lane::LaneWindow::capture`]) is read home
//! as captured, without the post-processing: [`DeviceAligner::read_capture`] copies its first
//! positions, `positions × heads × pitch × 2` bytes.

use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream};
use cudakit::element_count;
use half::f16;

use super::DeviceError;
use super::model::DeviceModel;
use super::staging::{Staging, Way};
use crate::align::{AlignMatrix, HeadAttention};
use crate::kernels::search::align::{ITEM_WORDS, encode_items};
use crate::kernels::search::{AlignBatch, AlignGeometry, AlignKernels, PlacedItem};
use crate::lane::LaneShape;
use crate::reference::align::{AlignItem, AlignPost};

/// FP16 values per captured line: the frames rounded up to 16 bytes (plan F7).
#[must_use]
pub fn capture_pitch(frames: usize) -> usize {
    frames.next_multiple_of(8)
}

/// The replay's capture buffers and the `walign` kernels of one lane.
#[derive(Debug)]
pub struct DeviceAligner {
    kernels: AlignKernels,
    post: AlignPost,
    /// Capture heads per position.
    pub(super) heads: usize,
    /// FP16 values per captured line.
    pub(super) pitch: usize,
    /// Encoder frames of a captured line.
    frames: usize,
    /// Rows below this capture.
    pub(super) replay_rows: usize,
    positions: usize,
    /// `[layers · decoder heads]`: capture head of each `(layer, head)`, or -1.
    pub(super) aslot: CudaSlice<i32>,
    /// `[A][T][heads][pitch]` FP16.
    pub(super) align: CudaSlice<u16>,
    /// `[R][T]`.
    pub(super) tprob: CudaSlice<f32>,
    items: CudaSlice<i32>,
    out: CudaSlice<u16>,
    /// Page-locked: the item record going up.
    items_up: Staging<i32>,
    /// Page-locked: a matrix or a capture coming home.
    host_out: Staging<u16>,
    /// Page-locked: the text tokens' probabilities coming home.
    host_tprob: Staging<f32>,
}

impl DeviceAligner {
    /// The buffers of a lane of `shape` over `model` that captures `heads`, the manifest's
    /// `(layer, head)` alignment heads, and post-processes them as `post` says (the manifest's
    /// [`crate::manifest::WordTiming::post`]).
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] when `shape` cannot align every group or does not count `heads`,
    /// or a head is outside the decoder; cudakit's error when the `walign` area is not built for
    /// this device or an allocation fails.
    pub fn new(
        model: &DeviceModel<'_>,
        shape: &LaneShape,
        heads: &[[usize; 2]],
        post: AlignPost,
    ) -> Result<Self, DeviceError> {
        let dims = model.dims();
        let layer_heads = dims.decoder_attention_heads;
        if !shape.aligns() || shape.capture_heads != heads.len() {
            return Err(DeviceError::Shape(format!(
                "a lane of {shape:?} cannot capture {} alignment heads",
                heads.len()
            )));
        }
        let mut aslot = vec![-1i32; dims.decoder_layers * layer_heads];
        for (k, [layer, head]) in heads.iter().enumerate() {
            let slot = aslot
                .get_mut(layer * layer_heads + head)
                .filter(|_| *head < layer_heads)
                .ok_or_else(|| DeviceError::Shape(format!("alignment head ({layer}, {head})")))?;
            *slot = i32::try_from(k).map_err(|_| DeviceError::Shape("heads".into()))?;
        }
        let runtime = model.runtime();
        let stream = runtime.stream();
        let (t, pitch) = (shape.positions, capture_pitch(shape.frames));
        let align_len = element_count("align", &[shape.replay_rows, t, heads.len(), pitch])?;
        let out_len = element_count("align out", &[t, shape.frames])?;
        let line_len = element_count("capture line", &[t, heads.len(), pitch])?;
        Ok(Self {
            kernels: AlignKernels::load(runtime)?,
            post,
            heads: heads.len(),
            pitch,
            frames: shape.frames,
            replay_rows: shape.replay_rows,
            positions: t,
            aslot: stream.clone_htod(&aslot)?,
            align: stream.alloc_zeros(align_len)?,
            tprob: stream.alloc_zeros(element_count("tprob", &[shape.rows(), t])?)?,
            items: stream.alloc_zeros(ITEM_WORDS)?,
            out: stream.alloc_zeros(out_len)?,
            items_up: Staging::new(stream, ITEM_WORDS, Way::Upload)?,
            host_out: Staging::new(stream, out_len.max(line_len), Way::Download)?,
            host_tprob: Staging::new(stream, t, Way::Download)?,
        })
    }

    /// Post-processes lane row `row`'s finished replay into `out` and waits for the device:
    /// the matrix of `item` and the probability of each text token.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a row without a capture buffer or an item that does not fit
    /// it; cudakit's or the driver's error when a launch or a copy fails.
    pub fn read(
        &mut self,
        stream: &Arc<CudaStream>,
        row: usize,
        item: AlignItem,
        out: &mut AlignMatrix,
    ) -> Result<(), DeviceError> {
        let (t, heads, pitch) = (self.positions, self.heads, self.pitch);
        let text = item.rows().saturating_sub(1);
        if row >= self.replay_rows || item.tokens > t || item.first + text >= t {
            return Err(DeviceError::Shape(format!(
                "replay row {row} of {} or an item of {} tokens",
                self.replay_rows, item.tokens
            )));
        }
        let placed = [PlacedItem { item, offset: 0 }];
        let words = encode_items(&placed)?;
        let staged = self.items_up.write()?;
        staged[..words.len()].copy_from_slice(&words);
        self.items_up
            .upload(stream, 0, &mut self.items.slice_mut(..words.len()))?;
        let line = t * heads * pitch;
        let mut capture = self.align.slice_mut(row * line..(row + 1) * line);
        let items = self.items.as_view();
        let batch = AlignBatch {
            geo: AlignGeometry {
                items: 1,
                heads,
                positions: t,
                pitch,
            },
            items: &items,
            placed: &placed,
            post: self.post,
        };
        let cells = item.rows() * item.frames;
        let mut matrix = self.out.slice_mut(..cells);
        self.kernels
            .post(stream, &mut capture, &batch, &mut matrix)?;
        self.host_out.download(stream, &self.out.slice(..cells))?;
        let first = row * t + item.first;
        self.host_tprob
            .download(stream, &self.tprob.slice(first..first + text))?;
        out.text_token_probs.clear();
        out.text_token_probs
            .extend_from_slice(&self.host_tprob.read()?[..text]);
        out.rows = item.rows();
        out.frames = item.frames;
        out.values.clear();
        out.values.extend(
            self.host_out.read()?[..cells]
                .iter()
                .map(|b| f16::from_bits(*b).to_f32()),
        );
        Ok(())
    }
}

impl DeviceAligner {
    /// Copies what lane row `row` captured at its first `positions` fed positions into `out`
    /// and waits for the device: the probabilities as the step wrote them, pitch dropped.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a row without a capture buffer or more positions than it
    /// holds; the driver's error when the copy fails.
    pub fn read_capture(
        &mut self,
        stream: &Arc<CudaStream>,
        row: usize,
        positions: usize,
        out: &mut HeadAttention,
    ) -> Result<(), DeviceError> {
        let (t, heads, pitch, frames) = (self.positions, self.heads, self.pitch, self.frames);
        if row >= self.replay_rows || positions == 0 || positions > t {
            return Err(DeviceError::Shape(format!(
                "capture row {row} of {} or {positions} positions of {t}",
                self.replay_rows
            )));
        }
        let start = row * t * heads * pitch;
        let lines = positions * heads;
        self.host_out
            .download(stream, &self.align.slice(start..start + lines * pitch))?;
        out.positions = positions;
        out.heads = heads;
        out.frames = frames;
        out.values.clear();
        out.values.reserve(lines * frames);
        for line in self.host_out.read()?[..lines * pitch].chunks_exact(pitch) {
            out.values
                .extend(line[..frames].iter().map(|b| f16::from_bits(*b).to_f32()));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_captured_line_of_1500_frames_is_padded_to_1504() {
        assert_eq!(capture_pitch(1500), 1504);
        assert_eq!(capture_pitch(8), 8);
    }
}
