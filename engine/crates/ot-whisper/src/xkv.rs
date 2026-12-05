//! Cross-attention K/V slots (plan sections 2.4 row 9, 5.0, 5.6).
//!
//! A window's encoder output is projected once per decoder layer (the fused `[2d, d]` xkv
//! GEMM, [`crate::layout::part::XKV_W`]) and packed by `wenc_xkv_pack` into a slot laid out
//! `[layer][k|v][head][frame][head_dim]` FP16, so the decoder's cross-attention reads one head's
//! keys as one contiguous `[frames][head_dim]` block. A lane owns `slots` of them; `xslot[g]`
//! names a group's slot (WN-3). This module is the layout both sides compute offsets with.

use crate::manifest::Dims;

/// Bytes per stored element (FP16).
pub const ELEMENT_BYTES: usize = 2;

/// The geometry of a lane's K/V slots.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct XkvLayout {
    /// Slots (windows held at once).
    pub slots: usize,
    /// Decoder layers.
    pub layers: usize,
    /// Decoder heads.
    pub heads: usize,
    /// Encoder positions (1,500).
    pub frames: usize,
    /// Head width (64 for every Whisper).
    pub head_dim: usize,
}

/// K or V half of a layer's slot entry.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Half {
    /// Keys.
    K = 0,
    /// Values.
    V = 1,
}

impl XkvLayout {
    /// The layout for `slots` windows of a model.
    #[must_use]
    pub fn new(dims: &Dims, slots: usize) -> Self {
        Self {
            slots,
            layers: dims.decoder_layers,
            heads: dims.decoder_attention_heads,
            frames: dims.max_source_positions,
            head_dim: dims.decoder_head_dim(),
        }
    }

    /// Elements of one slot.
    #[must_use]
    pub fn slot_elements(&self) -> usize {
        self.layers * 2 * self.heads * self.frames * self.head_dim
    }

    /// Bytes of one slot; a multiple of 16 for every Whisper (head_dim 64), so every slot,
    /// layer and head block starts on the 16-byte boundary cuBLASLt and the kernels need (F7).
    #[must_use]
    pub fn slot_bytes(&self) -> usize {
        self.slot_elements() * ELEMENT_BYTES
    }

    /// Bytes of all slots.
    #[must_use]
    pub fn bytes(&self) -> usize {
        self.slots * self.slot_bytes()
    }

    /// Element offset of one head's `[frames][head_dim]` block of `slot`, `layer` and `half`;
    /// frame `f` of it starts `f * head_dim` further on.
    #[must_use]
    pub fn head_block(&self, slot: usize, layer: usize, half: Half, head: usize) -> usize {
        (((slot * self.layers + layer) * 2 + half as usize) * self.heads + head)
            * self.frames
            * self.head_dim
    }

    /// Packs one layer's xkv GEMM output `[frames][2d]` (K columns then V columns, head-major
    /// within each) into `slot` of `out`: the host reference of `wenc_xkv_pack`.
    pub fn pack(&self, gemm: &[f32], slot: usize, layer: usize, out: &mut [f32]) {
        let d = self.heads * self.head_dim;
        for (frame, row) in gemm.chunks_exact(2 * d).enumerate().take(self.frames) {
            for (half, cols) in [(Half::K, &row[..d]), (Half::V, &row[d..])] {
                for (head, values) in cols.chunks_exact(self.head_dim).enumerate() {
                    let at = self.head_block(slot, layer, half, head) + frame * self.head_dim;
                    if let Some(dst) = out.get_mut(at..at + self.head_dim) {
                        dst.copy_from_slice(values);
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn turbo() -> Dims {
        Dims {
            num_mel_bins: 128,
            max_source_positions: 1500,
            max_target_positions: 448,
            d_model: 1280,
            encoder_layers: 32,
            decoder_layers: 4,
            encoder_attention_heads: 20,
            decoder_attention_heads: 20,
            encoder_ffn_dim: 5120,
            decoder_ffn_dim: 5120,
            vocab_size: 51866,
        }
    }

    #[test]
    fn a_turbo_slot_is_the_planned_30_7_mb_and_16_byte_aligned() {
        let layout = XkvLayout::new(&turbo(), 8);
        assert_eq!(layout.slot_bytes(), 30_720_000); // plan 2.5: 30.7 MB per window
        assert_eq!(layout.slot_bytes() % 16, 0);
        assert_eq!(
            layout.head_block(1, 0, Half::K, 0) * ELEMENT_BYTES,
            layout.slot_bytes()
        );
        assert_eq!(layout.head_block(0, 0, Half::K, 1), 1500 * 64);
        assert_eq!(layout.head_block(0, 0, Half::V, 0), 20 * 1500 * 64);
    }

    #[test]
    fn pack_puts_each_heads_columns_in_one_contiguous_block() {
        let layout = XkvLayout {
            slots: 2,
            layers: 2,
            heads: 2,
            frames: 3,
            head_dim: 2,
        };
        let d = 4;
        // gemm[frame][col] = 10 frame + col
        let gemm: Vec<f32> = (0..3)
            .flat_map(|f| (0..2 * d).map(move |c| (10 * f + c) as f32))
            .collect();
        let mut out = vec![0.0; layout.slots * layout.slot_elements()];
        layout.pack(&gemm, 1, 1, &mut out);
        let v_head1 = layout.head_block(1, 1, Half::V, 1);
        // V columns 4..8, head 1 = columns 6, 7, for frames 0, 1, 2.
        assert_eq!(
            &out[v_head1..v_head1 + 6],
            &[6.0, 7.0, 16.0, 17.0, 26.0, 27.0]
        );
        let written = out.iter().filter(|v| **v != 0.0).count();
        assert_eq!(written, 3 * 2 * d - 1); // every value but gemm[0][0] = 0
    }
}
