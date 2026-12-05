//! The lane's device state: every buffer of plan section 5.0's "lane device state" table, laid
//! out in one arena.
//!
//! This is the contract between the step kernels (LN-B2), the search kernels (LN-B4) and the
//! lane (LN-C1 now with a fixed set of `W = 1` rows, LN-C2 with refill and beams): each side
//! computes a buffer's address from the same [`LaneLayout`]. Everything that changes between
//! steps lives here, never in launch arguments (WN-3), so one captured graph replays every
//! step. Every buffer and every row of a buffer starts on a 16-byte boundary (F7).

/// Alignment of every buffer start and row pitch, bytes (cudakit `MATMUL_ALIGNMENT`).
pub const ALIGN: usize = 16;

/// Bits of a row's `flags` word.
pub mod flag {
    /// The row holds a hypothesis.
    pub const ACTIVE: u32 = 1;
    /// The row has finished; step kernels skip it.
    pub const DONE: u32 = 1 << 1;
    /// Cross-attention probabilities of the alignment heads are written for it.
    pub const CAPTURE: u32 = 1 << 2;
    /// Timestamp rules apply.
    pub const TIMESTAMPS: u32 = 1 << 3;
    /// Tokens are forced (the alignment replay), not chosen.
    pub const FORCED: u32 = 1 << 4;
}

/// Words of a group's `ctl` record, in order (all 32-bit).
pub mod ctl {
    /// Beam width or sampled rows, `u32`.
    pub const WIDTH: usize = 0;
    /// Temperature, `f32` (0 for greedy and beam search).
    pub const TEMPERATURE: usize = 1;
    /// Repetition penalty, `f32` (1 disables).
    pub const REPETITION_PENALTY: usize = 2;
    /// Sampling seed, low word, `u32`.
    pub const SEED_LO: usize = 3;
    /// Sampling seed, high word, `u32`.
    pub const SEED_HI: usize = 4;
    /// Step limit, `u32`.
    pub const MAX_LENGTH: usize = 5;
    /// Words per record (two reserved, so a record is 32 bytes).
    pub const WORDS: usize = 8;
}

/// Element type of a buffer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Elem {
    /// `i32`.
    I32,
    /// `u32`.
    U32,
    /// `f32`.
    F32,
    /// FP16.
    F16,
}

impl Elem {
    /// Bytes per element.
    #[must_use]
    pub fn bytes(self) -> usize {
        match self {
            Self::F16 => 2,
            Self::I32 | Self::U32 | Self::F32 => 4,
        }
    }
}

/// The sizes a lane is built for.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LaneShape {
    /// Groups `G` (one window each).
    pub groups: usize,
    /// Rows per group `W` (beams or sampled rows; 1 for greedy).
    pub width: usize,
    /// Positions per row `T` (`max_target_positions`, 448).
    pub positions: usize,
    /// Decoder layers.
    pub layers: usize,
    /// Model width.
    pub d_model: usize,
    /// Alignment heads captured per replay row.
    pub capture_heads: usize,
    /// Encoder positions (1,500).
    pub frames: usize,
    /// Replay rows `A` with capture buffers.
    pub replay_rows: usize,
    /// Beam patience (CTranslate2's `patience`, at least 1).
    pub patience: f32,
}

impl LaneShape {
    /// Rows `R = G × W`.
    #[must_use]
    pub fn rows(&self) -> usize {
        self.groups * self.width
    }

    /// Finished candidates kept per group, `C = round(W × patience)` (CTranslate2
    /// `src/decoding.cc:355-357`), at least 1.
    #[must_use]
    pub fn candidates(&self) -> usize {
        ((self.width as f32 * self.patience).round() as usize).max(1)
    }
}

/// One buffer of the arena.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Buffer {
    /// The name in the plan's table.
    pub name: &'static str,
    /// Element type.
    pub elem: Elem,
    /// Rows (the product of every dimension but the last).
    pub rows: usize,
    /// Elements per row (the last dimension).
    pub row_len: usize,
    /// Bytes from one row to the next, `row_len × elem` rounded up to [`ALIGN`].
    pub pitch: usize,
    /// Byte offset of the first row in the arena.
    pub offset: usize,
}

impl Buffer {
    /// Bytes the buffer spans.
    #[must_use]
    pub fn bytes(&self) -> usize {
        self.rows * self.pitch
    }
}

/// Every lane buffer at its offset.
#[derive(Debug, Clone, PartialEq)]
pub struct LaneLayout {
    /// The shape it was built for.
    pub shape: LaneShape,
    /// Buffers in the plan's order.
    pub buffers: Vec<Buffer>,
    /// Arena size in bytes.
    pub bytes: usize,
}

impl LaneLayout {
    /// Lays out the buffers of plan section 5.0 for `shape`.
    #[must_use]
    pub fn new(shape: LaneShape) -> Self {
        let (r, g, t) = (shape.rows(), shape.groups, shape.positions);
        let c = shape.candidates();
        let specs: [(&'static str, Elem, usize, usize); 18] = [
            ("tok", Elem::I32, r, t),
            ("pos", Elem::I32, 1, r),
            ("plen", Elem::I32, 1, r),
            ("flags", Elem::U32, 1, r),
            ("xslot", Elem::I32, 1, g),
            ("hist", Elem::I32, r, t),
            ("kc", Elem::F16, shape.layers * r * t, shape.d_model),
            ("vc", Elem::F16, shape.layers * r * t, shape.d_model),
            ("score", Elem::F32, 1, r),
            ("len", Elem::I32, 1, r),
            ("nsp", Elem::F32, 1, r),
            ("fin_score", Elem::F32, g, c),
            ("fin_len", Elem::I32, g, c),
            ("fin_hist", Elem::I32, g * c, t),
            ("ctl", Elem::U32, g, ctl::WORDS),
            (
                "align",
                Elem::F16,
                shape.replay_rows * t * shape.capture_heads,
                shape.frames,
            ),
            ("tprob", Elem::F32, shape.replay_rows, t),
            ("step", Elem::U32, 1, 1),
        ];
        let mut offset = 0;
        let buffers = specs
            .into_iter()
            .map(|(name, elem, rows, row_len)| {
                let pitch = (row_len * elem.bytes()).next_multiple_of(ALIGN);
                let buffer = Buffer {
                    name,
                    elem,
                    rows,
                    row_len,
                    pitch,
                    offset,
                };
                offset += buffer.bytes();
                buffer
            })
            .collect();
        Self {
            shape,
            buffers,
            bytes: offset,
        }
    }

    /// The buffer called `name`.
    #[must_use]
    pub fn buffer(&self, name: &str) -> Option<&Buffer> {
        self.buffers.iter().find(|b| b.name == name)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn turbo(groups: usize, width: usize) -> LaneShape {
        LaneShape {
            groups,
            width,
            positions: 448,
            layers: 4,
            d_model: 1280,
            capture_heads: 6,
            frames: 1500,
            replay_rows: 0,
            patience: 1.0,
        }
    }

    #[test]
    fn every_buffer_and_row_is_16_byte_aligned_and_none_overlap() {
        let layout = LaneLayout::new(LaneShape {
            replay_rows: 3,
            patience: 1.5,
            ..turbo(3, 5)
        });
        let mut end = 0;
        for b in &layout.buffers {
            assert_eq!(b.offset % ALIGN, 0, "{}", b.name);
            assert_eq!(b.pitch % ALIGN, 0, "{}", b.name);
            assert!(b.pitch >= b.row_len * b.elem.bytes(), "{}", b.name);
            assert_eq!(
                b.offset, end,
                "{} is not packed after its predecessor",
                b.name
            );
            end = b.offset + b.bytes();
        }
        assert_eq!(end, layout.bytes);
        // C = round(5 x 1.5) = 8 finished candidates per group.
        let fin = layout.buffer("fin_hist").map(|b| b.rows);
        assert_eq!(fin, Some(3 * 8));
    }

    #[test]
    fn turbo_kv_rows_at_eight_beam_five_groups_are_the_planned_0_37_gb() {
        let layout = LaneLayout::new(turbo(8, 5));
        let kv: usize = ["kc", "vc"]
            .iter()
            .filter_map(|n| layout.buffer(n))
            .map(Buffer::bytes)
            .sum();
        // plan 2.5: layers x 2 x 448 x 1280 x 2 B per row, 40 rows.
        assert_eq!(kv, 4 * 2 * 448 * 1280 * 2 * 40);
        assert!((kv as f64 / 1e9 - 0.367).abs() < 0.001);
    }

    #[test]
    fn a_capture_row_of_turbo_is_the_planned_8_1_mb() {
        let layout = LaneLayout::new(LaneShape {
            replay_rows: 1,
            ..turbo(1, 1)
        });
        let align = layout.buffer("align").map(Buffer::bytes);
        assert_eq!(align, Some(448 * 6 * 1504 * 2)); // 1500 frames padded to 1504 per row
    }
}
