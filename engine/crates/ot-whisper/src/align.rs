//! Word-timing alignment of a decoded window (WN plan section 5.9, LN-C4).
//!
//! The device replays a window's best hypothesis as a teacher-forced sequence, captures the
//! alignment heads' cross-attention and post-processes it into one matrix per window
//! ([`crate::reference::align::post`] is its host reference). The host then walks the matrix
//! with [`dtw::negative_dtw`]. The result has the shape of CTranslate2's
//! `WhisperAlignmentResult` (`include/ctranslate2/models/whisper.h`), which is the shape of
//! `ot-engine-asr`'s `Alignment` (wave-2 plan section 2.4), so the one word-assembly module takes
//! the native engine's alignments and the CTranslate2 bridge's alike.

pub mod dtw;

pub use dtw::{DtwError, negative_dtw};

/// One window's alignment: the DTW path as `(row, frame)` pairs, row 0 being
/// `<|notimestamps|>` and row `k` text token `k - 1`, frames of 20 ms; and the probability of
/// each text token.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Alignment {
    /// The path, `(row, frame)`.
    pub pairs: Vec<(u32, u32)>,
    /// `P(text token k)` under a softmax over the text vocabulary, one per text token.
    pub text_token_probs: Vec<f32>,
}

/// A window's post-processed alignment matrix as it comes off the device.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct AlignMatrix {
    /// Rows: `<|notimestamps|>` and the text tokens.
    pub rows: usize,
    /// Encoder frames of the window (`num_frames / 2`).
    pub frames: usize,
    /// `[rows][frames]`, row-major.
    pub values: Vec<f32>,
    /// `P(text token k)`, one per text token.
    pub text_token_probs: Vec<f32>,
}

impl AlignMatrix {
    /// Bytes this window's alignment moves off the device: the FP16 matrix and the FP32 text
    /// token probabilities, what [`crate::cuda::align::DeviceAligner::read`] copies.
    #[must_use]
    pub fn d2h_bytes(&self) -> usize {
        self.rows * self.frames * 2 + self.text_token_probs.len() * 4
    }

    /// The DTW path through the matrix. A window without frames (fewer than two mel frames, as
    /// CTranslate2 4.8.1 and later handle it) has an empty path.
    ///
    /// # Errors
    ///
    /// [`DtwError`] for a matrix of the wrong length or with a value that is not finite.
    pub fn alignment(&self) -> Result<Alignment, DtwError> {
        Ok(Alignment {
            pairs: negative_dtw(&self.values, self.rows, self.frames)?,
            text_token_probs: self.text_token_probs.clone(),
        })
    }
}

/// The alignment heads' cross-attention probabilities a decoding row fed, as the lane captured
/// them while it decoded (a window admitted with [`crate::lane::LaneWindow::capture`]): no
/// post-processing, every position from the first prompt token on.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct HeadAttention {
    /// Positions the row fed: the prompt, then each generated token that was fed back.
    pub positions: usize,
    /// Alignment heads, in the manifest's order.
    pub heads: usize,
    /// Encoder frames of 20 ms (the lane's, the whole 30 s window).
    pub frames: usize,
    /// `[positions][heads][frames]`, row-major.
    pub values: Vec<f32>,
}

impl HeadAttention {
    /// The probabilities head `head` gave the frames when position `position` was fed.
    #[must_use]
    pub fn row(&self, position: usize, head: usize) -> &[f32] {
        let at = (position * self.heads + head) * self.frames;
        &self.values[at..at + self.frames]
    }

    /// Bytes the capture moves off the device as FP16.
    #[must_use]
    pub fn d2h_bytes(&self) -> usize {
        self.values.len() * 2
    }
}
