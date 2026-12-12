//! Device bytes a CUDA lane allocates, by part, computed from the shapes its constructors
//! allocate (no device needed): what the lane leases from the VRAM governor before it allocates.
//!
//!
//! | Part | Allocated by |
//! |---|---|
//! | `lane` | `LaneBuffers::new` (rows, history, KV cache, finished store), the decoder's scratch, the cross K/V slots |
//! | `encoder` | `DeviceEncoder::new` for its batch class, and the device front end when it reads device PCM |
//! | `replay` | `DeviceAligner::new`: the alignment passes' buffers, and the decoding rows' capture only on a lane that captures its decode (AlignAtt) |
//!
//! A GPU test (`tests/cuda_lane_gpu.rs`) holds these figures to the memory the driver reports.

use cudakit::element_count;

use super::DeviceError;
use super::align::capture_pitch;
use super::encoder::scratch_lens;
use super::input::DeviceInput;
use super::pass::PassBuffers;
use super::state::pack_words;
use super::unfused::UnfusedAttention;
use crate::encoder::BATCH_CLASSES;
use crate::kernels::dec::CrossScratch;
use crate::kernels::search::MAX_CANDIDATES;
use crate::kernels::search::align::ITEM_WORDS;
use crate::lane::state::{LaneShape, ctl, gstate};
use crate::manifest::Dims;
use crate::xkv::XkvLayout;

/// A lane's device bytes by part.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LaneFootprint {
    /// Lane state, decoder scratch and cross K/V slots.
    pub lane: u64,
    /// The encoder's scratch for its batch class, and the device front end.
    pub encoder: u64,
    /// The decoding rows' capture and the alignment passes' buffers; 0 on a lane that does
    /// not align.
    pub replay: u64,
}

impl LaneFootprint {
    /// The footprint of a lane of `shape` over a model of `dims`, with the device front end when
    /// `device_input`.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a size that overflows.
    pub fn of(dims: &Dims, shape: &LaneShape, device_input: bool) -> Result<Self, DeviceError> {
        let largest = BATCH_CLASSES[BATCH_CLASSES.len() - 1];
        let batch = shape.groups.min(largest).max(1);
        Ok(Self {
            lane: lane_state(shape)? + decoder(dims, shape.rows())? + xkv(dims, shape.groups)?,
            encoder: encoder(dims, batch)?
                + if device_input {
                    DeviceInput::bytes(batch, dims.num_mel_bins)
                } else {
                    0
                },
            replay: replay(dims, shape)?,
        })
    }

    /// Every part.
    #[must_use]
    pub fn total(&self) -> u64 {
        self.lane + self.encoder + self.replay
    }
}

fn count(context: &'static str, shape: &[usize]) -> Result<u64, DeviceError> {
    Ok(element_count(context, shape)?.max(1) as u64)
}

/// `LaneBuffers::new`.
fn lane_state(s: &LaneShape) -> Result<u64, DeviceError> {
    let (r, g, t, f) = (s.rows(), s.groups, s.positions, s.finished_slots());
    let words = 2 * count("tok", &[r, t])?
        + 6 * count("row", &[r])?
        + count("xslot", &[g])?
        + 2 * count("fin", &[g, f])?
        + count("fin_hist", &[g, f, t])?
        + count("ctl", &[g, ctl::WORDS])?
        + count("gstate", &[g, gstate::WORDS])?
        + 2 * count("cand", &[r, MAX_CANDIDATES])?
        + count("pack", &[pack_words(s)])?;
    let cache = 2 * count("kc", &[s.layers, r, t, s.d_model])?;
    Ok(words * 4 + cache * 2)
}

/// `DeviceDecoder::new`: FP16 activations, FP32 logits, the cross-attention scratch.
fn decoder(dims: &Dims, rows: usize) -> Result<u64, DeviceError> {
    let d = dims.d_model;
    let halves = 3 * count("dec x", &[rows, d])?
        + count("dec qkv", &[rows, 3 * d])?
        + count("dec mlp", &[rows, dims.decoder_ffn_dim])?;
    let logits = count("dec logits", &[rows, dims.vocab_size])?;
    let cross = CrossScratch::bytes(
        rows,
        dims.decoder_attention_heads,
        dims.max_source_positions,
    )?;
    Ok(halves * 2 + logits * 4 + cross)
}

/// `CrossSlots::new`: one slot per group.
fn xkv(dims: &Dims, groups: usize) -> Result<u64, DeviceError> {
    let layout = XkvLayout::new(dims, groups);
    Ok(count("xkv", &[layout.slots, layout.slot_elements()])? * 2)
}

/// `DeviceEncoder::new` for `batch` windows: `mel`, `wide`, `mid`, `x` and `dx`, FP16, and the
/// unfused attention's one-head scratch, which only an sm_75 card allocates but every card
/// counts, so a lease does not depend on the tier (13.5 MB at 1,500 frames).
fn encoder(dims: &Dims, batch: usize) -> Result<u64, DeviceError> {
    let [mel, wide, mid, x] = scratch_lens(dims, batch)?;
    Ok(((mel + wide + mid + 2 * x) * 2 + batch * 4) as u64
        + UnfusedAttention::bytes(dims.max_source_positions))
}

/// `DeviceAligner::new`.
fn replay(dims: &Dims, s: &LaneShape) -> Result<u64, DeviceError> {
    if !s.aligns() {
        return Ok(0);
    }
    let t = s.positions;
    let capture = count(
        "align",
        &[s.replay_rows, t, s.capture_heads, capture_pitch(s.frames)],
    )?
    .max(1);
    // A pass of `t` rows: the matrices of `t` rows of every frame, one item record per row.
    let out = count("align out", &[t, s.frames])?;
    let items = count("align items", &[t, ITEM_WORDS])?;
    let aslot = count(
        "aslot",
        &[dims.decoder_layers, dims.decoder_attention_heads],
    )?;
    let pass = PassBuffers::bytes(s, s.capture_heads, capture_pitch(s.frames))?;
    Ok((capture + out) * 2 + (aslot + items) * 4 + pass)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn turbo() -> Dims {
        Dims {
            num_mel_bins: 128,
            vocab_size: 51_866,
            d_model: 1280,
            encoder_layers: 32,
            encoder_attention_heads: 20,
            encoder_ffn_dim: 5120,
            decoder_layers: 4,
            decoder_attention_heads: 20,
            decoder_ffn_dim: 5120,
            max_source_positions: 1500,
            max_target_positions: 448,
        }
    }

    fn shape(groups: usize, width: usize) -> LaneShape {
        let d = turbo();
        let mut s = LaneShape {
            groups,
            width,
            positions: d.max_target_positions,
            layers: d.decoder_layers,
            d_model: d.d_model,
            capture_heads: 6,
            frames: d.max_source_positions,
            replay_rows: 0,
            patience: 1.0,
        };
        s.replay_rows = s.replay_rows_needed();
        s
    }

    fn model_lane(groups: usize, width: usize) -> LaneShape {
        LaneShape::of_model(&turbo(), groups, width)
    }

    #[test]
    fn an_aligning_lane_holds_no_decode_capture_rows() -> Result<(), DeviceError> {
        let d = turbo();
        let plain = LaneFootprint::of(&d, &model_lane(8, 5).aligning(6), false)?;
        let capturing =
            LaneFootprint::of(&d, &model_lane(8, 5).aligning(6).capturing_decode(), false)?;
        // 36 capture rows (each group's first) of 448 positions x 6 heads x 1,504 pitch, FP16:
        // only AlignAtt reads them. The lane keeps one element, as the allocator refuses none.
        let rows = 36 * 448 * 6 * 1504 * 2;
        assert_eq!(capturing.replay - plain.replay, rows - 2);
        assert_eq!(capturing.lane, plain.lane);
        assert!(plain.replay > 0, "the alignment passes keep their buffers");
        assert_eq!(
            capturing.replay,
            LaneFootprint::of(&d, &shape(8, 5), false)?.replay
        );
        Ok(())
    }

    #[test]
    fn turbo_at_eight_groups_of_five_matches_the_plan_s_cost_model() -> Result<(), DeviceError> {
        // At G = 8, W = 5 the K/V slots and KV rows take about 0.25 + 0.37 GB
        // and the capture about 8 MB per replay row (36 rows: each group's first). The encoder's scratch reuses four buffers
        // (`encoder::tests`: about a quarter gigabyte for eight windows), below the plan's
        // 0.46 GB estimate of separate buffers.
        let f = LaneFootprint::of(&turbo(), &shape(8, 5), false)?;
        let gb = |b: u64| b as f64 / 1e9;
        assert!((0.6..0.7).contains(&gb(f.lane)), "lane {}", gb(f.lane));
        assert!(
            (0.2..0.3).contains(&gb(f.encoder)),
            "encoder {}",
            gb(f.encoder)
        );
        assert!(
            (0.25..0.35).contains(&gb(f.replay)),
            "replay {}",
            gb(f.replay)
        );
        Ok(())
    }

    #[test]
    fn fewer_groups_take_less_and_the_front_end_adds_its_scratch() -> Result<(), DeviceError> {
        let d = turbo();
        let big = LaneFootprint::of(&d, &shape(8, 5), false)?;
        let small = LaneFootprint::of(&d, &shape(4, 5), false)?;
        assert!(small.total() < big.total());
        let with_front = LaneFootprint::of(&d, &shape(8, 5), true)?;
        assert_eq!(
            with_front.encoder - big.encoder,
            DeviceInput::bytes(8, d.num_mel_bins)
        );
        Ok(())
    }
}
