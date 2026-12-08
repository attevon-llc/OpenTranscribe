//! Word-timing alignment of a decoded window.
//!
//! The device replays a window's best hypothesis as a teacher-forced sequence, captures the
//! alignment heads' cross-attention and post-processes it into one matrix per window
//! ([`crate::reference::align::post`] is its host reference). The host then walks the matrix
//! with [`dtw::negative_dtw`]. The result has the shape of CTranslate2's
//! `WhisperAlignmentResult` (`include/ctranslate2/models/whisper.h`), which is the shape of
//! `ot-engine-asr`'s `Alignment`, so the one word-assembly module takes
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

    /// Values of the matrix that are NaN or infinite. Step 2 of the post-processing
    /// z-normalises with epsilon 0 as CTranslate2 does, so a frame where a head gave every token
    /// the same attention (zero variance: in FP16 a frame far from the speech underflows to 0
    /// for all of them) is NaN in every row.
    #[must_use]
    pub fn non_finite(&self) -> usize {
        self.values.iter().filter(|v| !v.is_finite()).count()
    }

    /// The DTW path through the matrix. A window without frames (fewer than two mel frames, as
    /// CTranslate2 4.8.1 and later handle it) has an empty path. A value that is not finite
    /// ([`Self::non_finite`]) counts as 0, the limit of the z-normalisation with any positive
    /// epsilon at a frame without variance: such a frame favours no token, and the window's
    /// words are timed on the other frames instead of failing the job.
    ///
    /// # Errors
    ///
    /// [`DtwError`] for a matrix of the wrong length.
    pub fn alignment(&self) -> Result<Alignment, DtwError> {
        let pairs = if self.non_finite() == 0 {
            negative_dtw(&self.values, self.rows, self.frames)?
        } else {
            let finite: Vec<f32> = self
                .values
                .iter()
                .map(|v| if v.is_finite() { *v } else { 0.0 })
                .collect();
            negative_dtw(&finite, self.rows, self.frames)?
        };
        Ok(Alignment {
            pairs,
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

#[cfg(test)]
mod tests {
    use super::*;

    /// A frame where an alignment head gave every token the same attention (in FP16, frames far
    /// from the speech underflow to 0 for all of them) has zero variance over the tokens, so
    /// the z-normalisation with epsilon 0 writes NaN into that frame's column for every row.
    /// distil-large-v3 hit it on 2 of 18 AMI dev meetings and the whole job failed.
    fn matrix_with_a_nan_column() -> AlignMatrix {
        let (rows, frames) = (3, 6);
        let mut values: Vec<f32> = (0..rows * frames)
            .map(|k| {
                let (r, f) = (k / frames, k % frames);
                if r * 2 == f || r * 2 + 1 == f {
                    1.0
                } else {
                    -1.0
                }
            })
            .collect();
        for r in 0..rows {
            values[r * frames + 4] = f32::NAN;
        }
        values[1] = f32::INFINITY;
        AlignMatrix {
            rows,
            frames,
            values,
            text_token_probs: vec![0.5, 0.5],
        }
    }

    #[test]
    fn a_frame_without_variance_does_not_fail_the_window() {
        let m = matrix_with_a_nan_column();
        assert_eq!(m.non_finite(), 4);
        let a = m.alignment().unwrap_or_else(|e| panic!("{e}"));
        assert_eq!(a.pairs.first(), Some(&(0, 0)));
        assert_eq!(a.pairs.last(), Some(&(2, 5)));
        let rows: std::collections::BTreeSet<u32> = a.pairs.iter().map(|p| p.0).collect();
        assert_eq!(
            rows.len(),
            3,
            "every row is on the path: every token is timed"
        );
    }

    #[test]
    fn a_finite_matrix_is_aligned_as_before() {
        let mut m = matrix_with_a_nan_column();
        m.values
            .iter_mut()
            .filter(|v| !v.is_finite())
            .for_each(|v| *v = 0.0);
        assert_eq!(m.non_finite(), 0);
        let expected = negative_dtw(&m.values, m.rows, m.frames).unwrap_or_default();
        assert_eq!(m.alignment().map(|a| a.pairs).unwrap_or_default(), expected);
        assert_eq!(
            matrix_with_a_nan_column().alignment().map(|a| a.pairs).ok(),
            Some(expected)
        );
    }
}
