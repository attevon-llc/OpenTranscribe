//! `DeviceAligner`: a lane's alignment buffers on the device and its post-processing
//! (5.0 and 5.9).
//!
//! - `align` `[G][T][capture heads][pitch]` FP16, one row per group, written by `wdec_cross_pv`
//!   for a group's first row when it decodes flagged `CAPTURE`
//!   ([`crate::lane::LaneWindow::capture`]; capture stride `W`); `DeviceAligner::read_capture`
//!   copies a group's first positions home as captured, `positions × heads × pitch × 2` bytes.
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
use crate::kernels::dec::capture_len;
use crate::kernels::search::AlignKernels;
use crate::kernels::search::align::ITEM_WORDS;
use crate::lane::LaneShape;
use crate::reference::align::AlignPost;

/// FP16 values per captured line: the frames rounded up to 16 bytes (plan F7).
#[must_use]
pub(crate) fn capture_pitch(frames: usize) -> usize {
    frames.next_multiple_of(8)
}

/// FP16 values of a lane's decode-capture buffer (`align`), one row per group
/// ([`LaneShape::capture_rows`]), `None` for a lane without capture rows (one that only aligns,
/// `LaneShape::aligning`).
///
/// # Errors
///
/// [`DeviceError`] when the count overflows.
pub(crate) fn decode_capture_len(shape: &LaneShape) -> Result<Option<usize>, DeviceError> {
    if shape.capture_rows() == 0 {
        return Ok(None);
    }
    let len = capture_len(
        shape.capture_rows(),
        shape.positions,
        shape.capture_heads,
        capture_pitch(shape.frames),
    )?;
    Ok(Some(len))
}

/// The capture buffers, the alignment passes' buffers and the `walign` kernels of one lane.
#[derive(Debug)]
pub(crate) struct DeviceAligner {
    pub(super) kernels: AlignKernels,
    pub(super) post: AlignPost,
    /// Capture heads per position.
    pub(super) heads: usize,
    /// FP16 values per captured line.
    pub(super) pitch: usize,
    /// Encoder frames of a captured line.
    frames: usize,
    /// Capture rows: one per group on a lane that captures its decode, else 0.
    pub(super) capture_rows: usize,
    /// Lane rows per capture row (the lane's width): a group's first row captures.
    pub(super) stride: usize,
    positions: usize,
    /// `[layers · decoder heads]`: capture head of each `(layer, head)`, or -1.
    pub(super) aslot: CudaSlice<i32>,
    /// `[G][T][heads][pitch]` FP16; `None` on a lane without capture rows, whose steps pass no
    /// capture.
    pub(super) align: Option<CudaSlice<u16>>,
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
    pub(crate) fn new(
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
        let align_len = decode_capture_len(shape)?;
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
            capture_rows: shape.capture_rows(),
            stride: shape.width,
            positions: t,
            aslot: stream.clone_htod(&aslot)?,
            align: align_len.map(|n| stream.alloc_zeros(n)).transpose()?,
            pass,
            items: stream.alloc_zeros(items_len)?,
            out: stream.alloc_zeros(out_len)?,
            items_up: Staging::new(stream, items_len, Way::Upload)?,
            host_out: Staging::new(stream, out_len.max(line_len), Way::Download)?,
        })
    }
}

impl DeviceAligner {
    /// Copies what the first row of group `group` captured at its first `positions` fed
    /// positions into `out` and waits for the device: the probabilities as the step wrote them,
    /// pitch dropped.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a group without a capture row or more positions than it
    /// holds; the driver's error when the copy fails.
    pub(crate) fn read_capture(
        &mut self,
        stream: &Arc<CudaStream>,
        group: usize,
        positions: usize,
        out: &mut HeadAttention,
    ) -> Result<(), DeviceError> {
        let (t, heads, pitch, frames) = (self.positions, self.heads, self.pitch, self.frames);
        let align = self
            .align
            .as_ref()
            .filter(|_| group < self.capture_rows && positions > 0 && positions <= t)
            .ok_or_else(|| {
                DeviceError::Shape(format!(
                    "capture row of group {group} of {} or {positions} positions of {t}",
                    self.capture_rows
                ))
            })?;
        let start = group * t * heads * pitch;
        let lines = positions * heads;
        self.host_out
            .download(stream, &align.slice(start..start + lines * pitch))?;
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

    fn turbo_lane(groups: usize, width: usize) -> LaneShape {
        LaneShape {
            groups,
            width,
            positions: 448,
            layers: 4,
            d_model: 1280,
            capture_heads: 0,
            frames: 1500,
            decode_capture: false,
            patience: 1.0,
        }
    }

    /// The buffer handed to `wdec_cross_pv` must hold exactly what its capture contract
    /// (`kernels::dec::capture_len`) asks: a lane that only aligns has no capture rows, so it
    /// holds no buffer and passes no capture, rather than a placeholder the contract refuses.
    #[test]
    fn the_decode_capture_buffer_is_the_capture_contract_and_absent_without_rows()
    -> Result<(), DeviceError> {
        let contract = |s: &LaneShape| {
            capture_len(
                s.capture_rows(),
                s.positions,
                s.capture_heads,
                capture_pitch(s.frames),
            )
        };
        let aligning = turbo_lane(8, 5).aligning(6);
        assert_eq!(decode_capture_len(&aligning)?, None);
        let capturing = aligning.capturing_decode();
        let want = contract(&capturing)?;
        assert_eq!(want, 8 * 448 * 6 * 1504);
        assert_eq!(decode_capture_len(&capturing)?, Some(want));
        for groups in 1..=9 {
            let s = turbo_lane(groups, 5).aligning(6).capturing_decode();
            assert_eq!(decode_capture_len(&s)?, Some(contract(&s)?));
        }
        Ok(())
    }

    /// The decode capture holds one row per group (each group's first row, the only one a
    /// greedy window decodes on), not one per lane row up to the last group's first: a group
    /// times a row's bytes, whatever the width.
    #[test]
    fn the_decode_capture_allocates_groups_times_a_row_s_bytes() -> Result<(), DeviceError> {
        let row_bytes = 448 * 6 * 1504 * 2;
        for (groups, width) in [(1, 1), (3, 1), (8, 5), (4, 8)] {
            let s = turbo_lane(groups, width).aligning(6).capturing_decode();
            let bytes = decode_capture_len(&s)?.map(|n| n * 2);
            assert_eq!(bytes, Some(groups * row_bytes), "{groups} x {width}");
        }
        Ok(())
    }

    #[test]
    fn a_captured_line_of_1500_frames_is_padded_to_1504() {
        assert_eq!(capture_pitch(1500), 1504);
        assert_eq!(capture_pitch(8), 8);
    }
}
