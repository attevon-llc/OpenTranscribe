//! [`DeviceAligner`]: a lane's alignment buffers on the device and its post-processing
//! (5.0 and 5.9).
//!
//! - `align` `[A][T][capture heads][pitch]` FP16, written by `wdec_cross_pv` for decoding rows
//!   flagged `CAPTURE` ([`crate::lane::LaneWindow::capture`]); [`DeviceAligner::read_capture`]
//!   copies a row's first positions home as captured, `positions × heads × pitch × 2` bytes.
//!   `aslot` maps each decoder `(layer, head)` to its capture head.
//! - The alignment passes' buffers ([`super::pass`]): a decoded window's sequence runs as one
//!   pass of rows, then `walign_norm` and `walign_post` post-process the pass's capture and the
//!   `[rows][frames]` FP16 matrices and the text tokens' probabilities come home: that is all a
//!   window's alignment moves off the device, `rows × frames × 2 + text × 4` bytes
//!   ([`crate::align::AlignMatrix::d2h_bytes`]).
//!
//! Each of those copies goes through a page-locked buffer of its own ([`super::staging`]).

use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream};
use cudakit::element_count;
use half::f16;

use super::DeviceError;
use super::model::DeviceModel;
use super::pass::PassBuffers;
use super::staging::{Staging, Way};
#[cfg(doc)]
use crate::align::AlignMatrix;
use crate::align::HeadAttention;
use crate::kernels::search::AlignKernels;
use crate::kernels::search::align::ITEM_WORDS;
use crate::lane::LaneShape;
use crate::reference::align::AlignPost;

/// FP16 values per captured line: the frames rounded up to 16 bytes (plan F7).
#[must_use]
pub fn capture_pitch(frames: usize) -> usize {
    frames.next_multiple_of(8)
}

/// The capture buffers, the alignment passes' buffers and the `walign` kernels of one lane.
#[derive(Debug)]
pub struct DeviceAligner {
    pub(super) kernels: AlignKernels,
    pub(super) post: AlignPost,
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
    /// The alignment passes' row state, caches, capture and probabilities.
    pub(super) pass: PassBuffers,
    /// A pass's item records, one per window.
    pub(super) items: CudaSlice<i32>,
    /// A pass's matrices, packed.
    pub(super) out: CudaSlice<u16>,
    /// Page-locked: the item records going up.
    pub(super) items_up: Staging<i32>,
    /// Page-locked: the matrices or a capture coming home.
    pub(super) host_out: Staging<u16>,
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
        // A lane without decode capture holds one element: the device allocator refuses zero bytes.
        let align_len = element_count("align", &[shape.replay_rows, t, heads.len(), pitch])?.max(1);
        let pass = PassBuffers::new(stream, shape, heads.len(), pitch)?;
        // A pass's windows hold at most its rows of tokens, so its matrices at most that many
        // rows of every frame; one window per row at most.
        let out_len = element_count("align out", &[pass.capacity(), shape.frames])?;
        let items_len = element_count("align items", &[pass.capacity(), ITEM_WORDS])?;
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
            pass,
            items: stream.alloc_zeros(items_len)?,
            out: stream.alloc_zeros(out_len)?,
            items_up: Staging::new(stream, items_len, Way::Upload)?,
            host_out: Staging::new(stream, out_len.max(line_len), Way::Download)?,
        })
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
