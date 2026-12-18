//! The three matrices the algorithm moves around, as plain row-major buffers.

use crate::DiartError;

fn check(what: &'static str, got: usize, rows: usize, cols: usize) -> Result<(), DiartError> {
    let want = rows * cols;
    if got == want {
        Ok(())
    } else {
        Err(DiartError::Shape { what, got, want })
    }
}

/// A local segmentation: `frames` rows of `speakers` activations, as the model emits them (f32).
#[derive(Debug, Clone, PartialEq)]
pub struct Segmentation {
    frames: usize,
    speakers: usize,
    data: Vec<f32>,
}

impl Segmentation {
    /// Wraps row-major `frames` x `speakers` activations.
    ///
    /// # Errors
    ///
    /// [`DiartError::Shape`] when `data` is not `frames * speakers` long.
    pub fn new(frames: usize, speakers: usize, data: Vec<f32>) -> Result<Self, DiartError> {
        check("segmentation", data.len(), frames, speakers)?;
        Ok(Self {
            frames,
            speakers,
            data,
        })
    }

    /// Frames (rows).
    #[must_use]
    pub fn frames(&self) -> usize {
        self.frames
    }

    /// Local speakers (columns).
    #[must_use]
    pub fn speakers(&self) -> usize {
        self.speakers
    }

    /// The activations of one local speaker, frame by frame.
    pub fn column(&self, speaker: usize) -> impl Iterator<Item = f32> + '_ {
        self.data
            .iter()
            .skip(speaker)
            .step_by(self.speakers)
            .copied()
    }
}

/// One embedding per local speaker (f32), row-major.
#[derive(Debug, Clone, PartialEq)]
pub struct Embeddings {
    speakers: usize,
    dim: usize,
    data: Vec<f32>,
}

impl Embeddings {
    /// Wraps row-major `speakers` x `dim` embeddings.
    ///
    /// # Errors
    ///
    /// [`DiartError::Shape`] when `data` is not `speakers * dim` long.
    pub fn new(speakers: usize, dim: usize, data: Vec<f32>) -> Result<Self, DiartError> {
        check("embeddings", data.len(), speakers, dim)?;
        Ok(Self {
            speakers,
            dim,
            data,
        })
    }

    /// Local speakers (rows).
    #[must_use]
    pub(crate) fn speakers(&self) -> usize {
        self.speakers
    }

    /// Embedding size.
    #[must_use]
    pub(crate) fn dim(&self) -> usize {
        self.dim
    }

    /// One speaker's embedding.
    pub fn row(&self, speaker: usize) -> &[f32] {
        self.data
            .chunks_exact(self.dim.max(1))
            .nth(speaker)
            .unwrap_or_default()
    }
}

/// Scores per frame and speaker in f64: a segmentation permuted onto global speakers, or the
/// aggregate of several of them.
#[derive(Debug, Clone, PartialEq)]
pub struct Scores {
    frames: usize,
    speakers: usize,
    data: Vec<f64>,
}

impl Scores {
    /// Wraps row-major `frames` x `speakers` scores.
    ///
    /// # Errors
    ///
    /// [`DiartError::Shape`] when `data` is not `frames * speakers` long.
    pub fn new(frames: usize, speakers: usize, data: Vec<f64>) -> Result<Self, DiartError> {
        check("scores", data.len(), frames, speakers)?;
        Ok(Self {
            frames,
            speakers,
            data,
        })
    }

    /// All zeros.
    pub(crate) fn zeros(frames: usize, speakers: usize) -> Self {
        Self {
            frames,
            speakers,
            data: vec![0.0; frames * speakers],
        }
    }

    /// Frames (rows).
    #[must_use]
    pub fn frames(&self) -> usize {
        self.frames
    }

    /// Speakers (columns).
    #[must_use]
    pub(crate) fn speakers(&self) -> usize {
        self.speakers
    }

    /// One frame's scores.
    #[must_use]
    pub fn row(&self, frame: usize) -> &[f64] {
        self.data
            .chunks_exact(self.speakers.max(1))
            .nth(frame)
            .unwrap_or_default()
    }

    /// The row-major values.
    #[must_use]
    pub fn values(&self) -> &[f64] {
        &self.data
    }

    /// Sets one column from an iterator of per-frame values.
    pub(crate) fn set_column(&mut self, speaker: usize, values: impl Iterator<Item = f64>) {
        let step = self.speakers;
        for (slot, value) in self.data.iter_mut().skip(speaker).step_by(step).zip(values) {
            *slot = value;
        }
    }
}
