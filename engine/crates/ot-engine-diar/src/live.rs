//! The two model calls online (live) diarization makes on the loaded speakrs models every tick:
//! the local segmentation of a batch of windows, and one masked embedding per local speaker of
//! those windows. The clustering that follows is `ot-diart`'s, on the live side; this crate only
//! runs the models.
//!
//! Both are units on the model runner like `Embed`: one call per unit, one weight copy shared
//! with batch diarization and the voiceprints, so live centroids and stored voiceprints share
//! one embedding space.

#[cfg(any(test, feature = "test-support", feature = "backend"))]
use crate::error::DiarError;

/// One window's local segmentation: `frames` rows of `speakers` activations, decoded from the
/// model's powerset classes to per-speaker activity (speakrs' `PowersetMapping::hard_decode`,
/// the decode its batch pipeline uses), so every value is 0 or 1.
#[derive(Debug, Clone, PartialEq)]
pub struct LocalActivity {
    /// Frames of the window (589 for segmentation-3.0's 10 s window).
    pub frames: usize,
    /// Local speakers (3 for segmentation-3.0).
    pub speakers: usize,
    /// Row-major `frames` x `speakers`.
    pub values: Vec<f32>,
}

impl LocalActivity {
    /// Wraps row-major activations.
    ///
    /// # Errors
    ///
    /// [`DiarError::Inference`] when `values` is not `frames * speakers` long.
    #[cfg(any(test, feature = "test-support", feature = "backend"))]
    pub(crate) fn new(frames: usize, speakers: usize, values: Vec<f32>) -> Result<Self, DiarError> {
        if values.len() != frames * speakers {
            return Err(DiarError::Inference(format!(
                "segmentation has {} values, expected {frames} x {speakers}",
                values.len()
            )));
        }
        Ok(Self {
            frames,
            speakers,
            values,
        })
    }

    /// One local speaker's activations, frame by frame.
    pub fn column(&self, speaker: usize) -> impl Iterator<Item = f32> + '_ {
        self.values
            .iter()
            .skip(speaker)
            .step_by(self.speakers.max(1))
            .copied()
    }

    /// The overlap-cleaned activations: a frame where two or more speakers are active is zeroed
    /// for every speaker. This is speakrs' `clean_masks` rule (`pipeline/clustering.rs`, 0.8.1),
    /// which its batch embedding prefers when the clean mask keeps enough frames; it is
    /// crate-private there, so the live path states it here.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn clean(&self) -> Vec<f32> {
        let width = self.speakers.max(1);
        self.values
            .chunks_exact(width)
            .flat_map(|row| {
                let single = row.iter().sum::<f32>() < 2.0;
                row.iter().map(move |&v| if single { v } else { 0.0 })
            })
            .collect()
    }
}

/// Local speakers of segmentation-3.0.
#[cfg(any(test, feature = "test-support", feature = "backend"))]
pub(crate) const LOCAL_SPEAKERS: usize = 3;

/// segmentation-3.0's powerset classes in output order: the empty set, the single speakers, then
/// the pairs in lexicographic order. It is pyannote.audio's `Powerset` order, which speakrs'
/// `PowersetMapping::new(3, 2)` builds with its `combinations` helper (`src/powerset.rs`, 0.8.1).
/// speakrs exports that type only under its private `_metrics` feature, so the table is stated
/// here and checked against the class count in the tests below.
#[cfg(any(test, feature = "backend"))]
const POWERSET: [&[usize]; 7] = [&[], &[0], &[1], &[2], &[0, 1], &[0, 2], &[1, 2]];

/// Hard-decodes one window's powerset logits (`frames` rows of 7 classes, row-major) to
/// per-speaker activity: each frame takes its highest class (the first on a tie, as an argmax
/// does), and that class's speakers are active. This is `PowersetMapping::hard_decode`.
///
/// # Errors
///
/// [`DiarError::Inference`] when `logits` is not a whole number of 7-class rows.
#[cfg(any(test, feature = "backend"))]
pub(crate) fn decode_powerset(logits: &[f32]) -> Result<LocalActivity, DiarError> {
    let classes = POWERSET.len();
    if logits.is_empty() || !logits.len().is_multiple_of(classes) {
        return Err(DiarError::Inference(format!(
            "segmentation logits have {} values, not rows of {classes} classes",
            logits.len()
        )));
    }
    let frames = logits.len() / classes;
    let mut values = vec![0.0_f32; frames * LOCAL_SPEAKERS];
    for (row, out) in logits
        .chunks_exact(classes)
        .zip(values.chunks_exact_mut(LOCAL_SPEAKERS))
    {
        let mut best = 0;
        for (class, &v) in row.iter().enumerate() {
            if v > row[best] {
                best = class;
            }
        }
        for &speaker in POWERSET[best] {
            out[speaker] = 1.0;
        }
    }
    LocalActivity::new(frames, LOCAL_SPEAKERS, values)
}

/// One masked embedding: a local speaker of one window of the same call.
#[derive(Debug, Clone, PartialEq)]
pub struct MaskedItem {
    /// Index of the window in the call's window list.
    pub window: usize,
    /// The speaker's frame weights over the window.
    pub mask: Vec<f32>,
    /// The same weights with overlapped frames zeroed (`LocalActivity::clean`); speakrs uses
    /// it when it keeps enough frames for an embedding, and `mask` otherwise.
    pub clean_mask: Vec<f32>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_class_decodes_to_its_speaker_set() {
        let mut logits = Vec::new();
        for class in 0..7 {
            logits.extend((0..7).map(|c| if c == class { 2.0 } else { -1.0 }));
        }
        let a = decode_powerset(&logits).unwrap_or_else(|e| panic!("{e}"));
        assert_eq!((a.frames, a.speakers), (7, 3));
        let rows: Vec<&[f32]> = a.values.chunks_exact(3).collect();
        let expect: [[f32; 3]; 7] = [
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
            [1.0, 1.0, 0.0],
            [1.0, 0.0, 1.0],
            [0.0, 1.0, 1.0],
        ];
        for (row, want) in rows.iter().zip(expect) {
            assert_eq!(*row, want);
        }
    }

    #[test]
    fn logits_that_are_not_whole_rows_are_refused() {
        assert!(decode_powerset(&[0.0; 8]).is_err());
        assert!(decode_powerset(&[]).is_err());
    }

    #[test]
    fn the_clean_mask_drops_overlapped_frames_only() {
        let a = LocalActivity::new(3, 3, vec![1.0, 0.0, 0.0, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0])
            .unwrap_or_else(|e| panic!("{e}"));
        assert_eq!(a.clean(), vec![1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0]);
        assert_eq!(a.column(2).collect::<Vec<_>>(), vec![0.0, 0.0, 1.0]);
    }
}
