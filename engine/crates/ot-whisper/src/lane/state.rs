//! The lane's device state: every buffer of the lane device state, laid
//! out in one arena.
//!
//! This is the contract between the step kernels, the search kernels and the
//! lane (first with a fixed set of `W = 1` rows, then with refill and beams): each side
//! computes a buffer's address from the same [`LaneLayout`]. Everything that changes between
//! steps lives here, never in launch arguments, so one captured graph replays every
//! step. Every buffer and every row of a buffer starts on a 16-byte boundary (F7).
//!
//! **History table.** `hist[r][j]` names the physical row of the same group that holds
//! position `j` of row `r`'s hypothesis: its token is `tok[hist[r][j]][j]` and its keys and values
//! sit at `(hist[r][j], j)` of `kc`/`vc`. A slot `(row, j)` is written once, at the step that
//! produced position `j`, so beams share prefixes and a reorder copies one index row, never a
//! cache. A group's prompt is fed to its first row only; the other rows point at it.
//!
//! Refill and beams added to the original table: the `ctl` words after [`ctl::MAX_LENGTH`], the per-group
//! search counters `gstate` ([`gstate`]), and room for `C + W - 1` finished candidates per group
//! (`LaneShape::finished_slots`), because up to `W` can finish in the step that reaches `C`.

/// Alignment of every buffer start and row pitch, bytes (cudakit `MATMUL_ALIGNMENT`).
#[cfg(test)]
pub(crate) const ALIGN: usize = 16;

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
    /// Tokens are forced (an alignment pass's rows), not chosen.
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
    /// Step limit, `u32` (see [`crate::search::step_limit`]).
    pub const MAX_LENGTH: usize = 5;
    /// Length penalty, `f32`.
    pub const LENGTH_PENALTY: usize = 6;
    /// Finished candidates that end a beam window, `round(W × patience)`, `u32`.
    pub const CANDIDATES: usize = 7;
    /// Hypotheses returned, `u32`.
    pub const NUM_HYPOTHESES: usize = 8;
    /// Index of `<|startoftranscript|>` in the prompt (the no-speech position), `u32`.
    pub const SOT_INDEX: usize = 9;
    /// Max initial timestamp index, `u32` (read when the `TIMESTAMPS` flag is set).
    pub const MAX_INITIAL_TIMESTAMP: usize = 10;
    /// Window index of the sampling key, `u32`.
    pub const WINDOW: usize = 11;
    /// How the rows choose tokens, `u32`: [`MODE_BEAM`], [`MODE_GREEDY`] or [`MODE_SAMPLE`].
    pub const MODE: usize = 12;
    /// Words per record (three reserved, so a record is 64 bytes).
    pub(crate) const WORDS: usize = 16;

    /// Beam search over `WIDTH` beams.
    pub const MODE_BEAM: u32 = 0;
    /// One greedy row.
    pub const MODE_GREEDY: u32 = 1;
    /// `WIDTH` sampled rows.
    pub const MODE_SAMPLE: u32 = 2;
}

/// Words of a group's `gstate` record: the search counters the device keeps between steps.
pub mod gstate {
    /// Hypotheses finished so far (all of them, stored or not).
    pub const FINISHED: usize = 0;
    /// 1 once a top beam candidate has finished.
    pub const TOP_FINISHED: usize = 1;
    /// Finished candidates held in `fin_*`.
    pub const STORED: usize = 2;
    /// [`RUNNING`] or [`DONE`].
    pub const STATUS: usize = 3;
    /// 0 while the prompt is fed, 1 once the first token has been chosen.
    pub const PHASE: usize = 4;
    /// Words per record (three reserved).
    pub(crate) const WORDS: usize = 8;

    /// The group is decoding.
    pub const RUNNING: u32 = 0;
    /// The group has finished; its results can be read.
    pub const DONE: u32 = 1;
}

/// Element type of a buffer.
#[cfg(test)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Elem {
    /// `i32`.
    I32,
    /// `u32`.
    U32,
    /// `f32`.
    F32,
    /// FP16.
    F16,
}

#[cfg(test)]
impl Elem {
    /// Bytes per element.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn bytes(self) -> usize {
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
    /// Alignment heads: captured per decode-capture row, and read by the alignment passes.
    pub capture_heads: usize,
    /// Encoder positions (1,500).
    pub frames: usize,
    /// Whether each group keeps a decode-capture row (AlignAtt only: [`Self::capturing_decode`]);
    /// false for a lane that only aligns, whose passes hold their own buffers. Only a group's
    /// first row captures, so the lane holds one capture row per group ([`Self::capture_rows`]).
    pub decode_capture: bool,
    /// Beam patience (CTranslate2's `patience`, at least 1).
    pub patience: f32,
}

impl LaneShape {
    /// The lane of a model of `dims` with `groups` groups of `width` rows, patience 1 (the
    /// batched pipeline's) and no capture buffers.
    #[must_use]
    pub fn of_model(dims: &crate::manifest::Dims, groups: usize, width: usize) -> Self {
        Self {
            groups,
            width,
            positions: dims.max_target_positions,
            layers: dims.decoder_layers,
            d_model: dims.d_model,
            capture_heads: 0,
            frames: dims.max_source_positions,
            decode_capture: false,
            patience: 1.0,
        }
    }

    /// This lane aligning every group's windows on `heads` capture heads. The alignment passes
    /// (`cuda::pass`) hold their own buffers, so the lane keeps no decode-capture rows:
    /// [`Self::capturing_decode`] adds them.
    #[must_use]
    pub fn aligning(mut self, heads: usize) -> Self {
        self.capture_heads = heads;
        self
    }

    /// This lane with a capture row for each group, so a greedy window can capture its decode
    /// (AlignAtt reads the decoder's attention while it decodes).
    #[must_use]
    pub fn capturing_decode(mut self) -> Self {
        self.decode_capture = true;
        self
    }

    /// Rows `R = G × W`.
    #[must_use]
    pub fn rows(&self) -> usize {
        self.groups * self.width
    }

    /// Finished candidates kept per group, `C = round(W × patience)` (CTranslate2
    /// `src/decoding.cc:355-357`), at least 1.
    #[must_use]
    pub(crate) fn candidates(&self) -> usize {
        ((self.width as f32 * self.patience).round() as usize).max(1)
    }

    /// Finished candidates stored per group, `C + W - 1`: a group stops at the step where its
    /// count reaches `C`, and up to `W` finish in that step. With a length penalty of 0 more can
    /// finish (the window then ends on the top beam); the store keeps the best of them.
    #[must_use]
    pub(crate) fn finished_slots(&self) -> usize {
        self.candidates() + self.width - 1
    }

    /// The spans a lane launches step graphs for: the powers of two below `G`, then `G`.
    #[must_use]
    pub(crate) fn spans(&self) -> Vec<usize> {
        let mut spans: Vec<usize> = (0..usize::BITS)
            .map(|k| 1usize << k)
            .take_while(|s| *s < self.groups)
            .collect();
        spans.push(self.groups);
        spans
    }

    /// Decode-capture rows the lane holds: one per group when it captures its decode, else 0.
    /// Only a group's first row is ever flagged `CAPTURE` (a greedy window decodes on it alone,
    /// and the search kernels clear the flag on every row they write), and its capture is read
    /// back by group, so row `g` of the buffer is group `g`'s: the step writes lane row `r` to
    /// capture row `r / W` when `W` divides `r` (`wdec_cross_pv`'s capture stride).
    #[must_use]
    pub fn capture_rows(&self) -> usize {
        if self.decode_capture { self.groups } else { 0 }
    }

    /// Whether a window of every group can be aligned: alignment heads are set.
    #[must_use]
    pub fn aligns(&self) -> bool {
        self.capture_heads > 0 && self.groups > 0
    }

    /// Whether a greedy window of every group can capture its decode: the lane aligns and keeps
    /// a capture row per group.
    #[must_use]
    pub fn captures_decode(&self) -> bool {
        self.aligns() && self.decode_capture
    }

    /// The span that covers groups `0..=last`: the next power of two, at most `G` (scriptrs'
    /// `DecodeLane::span`, `src/cuda/decoder.rs:960-967`).
    #[must_use]
    pub(crate) fn span_of(&self, last: usize) -> usize {
        (last + 1).next_power_of_two().min(self.groups)
    }
}

/// One buffer of the arena.
#[cfg(test)]
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Buffer {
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

#[cfg(test)]
impl Buffer {
    /// Bytes the buffer spans.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn bytes(&self) -> usize {
        self.rows * self.pitch
    }
}

/// Every lane buffer at its offset.
#[cfg(test)]
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct LaneLayout {
    /// The shape it was built for.
    pub shape: LaneShape,
    /// Buffers in the plan's order.
    pub buffers: Vec<Buffer>,
    /// Arena size in bytes.
    pub bytes: usize,
}

#[cfg(test)]
impl LaneLayout {
    /// Lays out the lane buffers for `shape`.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn new(shape: LaneShape) -> Self {
        let (r, g, t) = (shape.rows(), shape.groups, shape.positions);
        let c = shape.finished_slots();
        let specs: [(&'static str, Elem, usize, usize); 19] = [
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
            ("gstate", Elem::U32, g, gstate::WORDS),
            (
                "align",
                Elem::F16,
                shape.capture_rows() * t * shape.capture_heads,
                shape.frames,
            ),
            ("tprob", Elem::F32, shape.capture_rows(), t),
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
    #[cfg(test)]
    #[must_use]
    pub(crate) fn buffer(&self, name: &str) -> Option<&Buffer> {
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
            decode_capture: false,
            patience: 1.0,
        }
    }

    #[test]
    fn every_buffer_and_row_is_16_byte_aligned_and_none_overlap() {
        let layout = LaneLayout::new(LaneShape {
            decode_capture: true,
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
        // C = round(5 x 1.5) = 8, and up to W = 5 finish in the step that reaches it: 8 + 4.
        let fin = layout.buffer("fin_hist").map(|b| b.rows);
        assert_eq!(fin, Some(3 * 12));
    }

    #[test]
    fn spans_are_powers_of_two_capped_at_the_group_count() {
        assert_eq!(turbo(1, 1).spans(), [1]);
        assert_eq!(turbo(8, 5).spans(), [1, 2, 4, 8]);
        assert_eq!(turbo(6, 5).spans(), [1, 2, 4, 6]);
        let six = turbo(6, 5);
        assert_eq!(
            (0..6).map(|g| six.span_of(g)).collect::<Vec<_>>(),
            [1, 2, 4, 4, 6, 6]
        );
    }

    #[test]
    fn turbo_kv_rows_at_eight_beam_five_groups_are_the_planned_0_37_gb() {
        let layout = LaneLayout::new(turbo(8, 5));
        let kv: usize = ["kc", "vc"]
            .iter()
            .filter_map(|n| layout.buffer(n))
            .map(Buffer::bytes)
            .sum();
        // Layers x 2 x 448 x 1280 x 2 B per row, 40 rows.
        assert_eq!(kv, 4 * 2 * 448 * 1280 * 2 * 40);
        assert!((kv as f64 / 1e9 - 0.367).abs() < 0.001);
    }

    #[test]
    fn a_capture_row_of_turbo_is_the_planned_8_1_mb() {
        let layout = LaneLayout::new(turbo(1, 1).capturing_decode());
        let align = layout.buffer("align").map(Buffer::bytes);
        assert_eq!(align, Some(448 * 6 * 1504 * 2)); // 1500 frames padded to 1504 per row
    }

    #[test]
    fn a_capturing_lane_holds_one_capture_row_per_group_whatever_its_width() {
        for (groups, width) in [(1, 1), (3, 1), (8, 5), (6, 8)] {
            let plain = turbo(groups, width);
            assert_eq!(plain.capture_rows(), 0);
            let capturing = plain.capturing_decode();
            assert_eq!(capturing.capture_rows(), groups, "{groups} x {width}");
            assert!(capturing.captures_decode());
        }
    }
}
