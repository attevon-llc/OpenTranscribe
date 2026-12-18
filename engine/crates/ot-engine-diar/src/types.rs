//! The diarization result types the engine hands to its callers, free of speakrs types.

use std::fmt;

/// Matrix-multiply precision of a model.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Math {
    /// Full fp32.
    Fp32,
    /// TensorFloat-32.
    Tf32,
}

impl Math {
    /// The config spelling.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Fp32 => "fp32",
            Self::Tf32 => "tf32",
        }
    }
}

/// Dimension of a speaker embedding (WeSpeaker ResNet34).
pub const EMBEDDING_DIM: usize = 256;

/// One 256-dimensional speaker embedding.
pub type Vector = [f32; EMBEDDING_DIM];

/// A speaker label such as `SPEAKER_00`. The index is the cluster speakrs assigned.
#[derive(Debug, Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct SpeakerLabel(String);

impl SpeakerLabel {
    #[cfg(any(test, feature = "test-support"))]
    const PREFIX: &'static str = "SPEAKER_";

    /// The label of cluster `index` (`SPEAKER_00`, `SPEAKER_01`, ...).
    #[cfg(any(test, feature = "test-support"))]
    #[must_use]
    pub(crate) fn from_index(index: usize) -> Self {
        Self(format!("{}{index:02}", Self::PREFIX))
    }

    /// Wraps a label produced elsewhere (speakrs, a request) without checking its form.
    #[cfg(any(test, feature = "test-support", feature = "backend"))]
    #[must_use]
    pub(crate) fn new(label: impl Into<String>) -> Self {
        Self(label.into())
    }

    /// The label text.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn as_str(&self) -> &str {
        &self.0
    }

    /// The cluster index when the label has the `SPEAKER_NN` form.
    #[cfg(test)]
    #[must_use]
    pub(crate) fn index(&self) -> Option<usize> {
        self.0.strip_prefix(Self::PREFIX)?.parse().ok()
    }
}

impl fmt::Display for SpeakerLabel {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

/// One speaker turn.
#[derive(Debug, Clone, PartialEq)]
pub struct Turn {
    /// Start, seconds.
    pub start: f64,
    /// End, seconds.
    pub end: f64,
    /// The speaker.
    pub speaker: SpeakerLabel,
}

/// A speaker's centroid embedding, L2-normalised.
#[derive(Debug, Clone, PartialEq)]
pub struct Centroid {
    /// The speaker.
    pub label: SpeakerLabel,
    /// The unit vector.
    pub vector: Vector,
    /// Chunk embeddings averaged into it.
    pub chunk_count: u32,
    /// Speech of this speaker, seconds.
    pub speech_seconds: f64,
}

/// A stretch where at least two speakers are active.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Region {
    /// Start, seconds.
    pub start: f64,
    /// End, seconds.
    pub end: f64,
}

/// Overlapping-speech regions of a recording.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct OverlapInfo {
    /// The regions, in time order.
    pub regions: Vec<Region>,
}

impl OverlapInfo {
    /// Total overlapping time, seconds.
    #[must_use]
    pub fn duration(&self) -> f64 {
        self.regions.iter().map(|r| r.end - r.start).sum()
    }
}

/// A gender verdict for one speaker (feature `gender`; absent otherwise).
#[derive(Debug, Clone, PartialEq)]
pub struct Gender {
    /// `male` or `female`.
    pub label: String,
    /// Classifier confidence, 0 to 1.
    pub confidence: f64,
    /// Windows classified.
    pub windows: u32,
}

/// Where the time of one diarization went, seconds.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct DiarTimings {
    /// Waiting in the model runner's queue.
    pub queued: f64,
    /// Segmentation and embedding on the device.
    pub infer: f64,
    /// Clustering and reconstruction on the CPU pool.
    pub cluster: f64,
}

/// The recording to diarize: the whole file as 16 kHz mono f32.
#[derive(Debug, Clone, Copy)]
pub struct DiarInput<'a> {
    /// The samples (a mapped spool in production).
    pub audio: &'a [f32],
    /// An id for the RTTM output.
    pub file_id: &'a str,
}

/// What a request asks of diarization. The speaker count is never an input: the engine detects
/// any number of speakers itself.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct DiarOptions {
    /// Compute and return one centroid per speaker (biometric: callers gate it on consent).
    pub return_centroids: bool,
    /// Classify each speaker's gender (biometric; same gates).
    pub request_gender: bool,
}

/// The mapped result of one diarization.
#[derive(Debug, Clone, PartialEq)]
pub struct Diarization {
    /// Turns with no overlap between speakers.
    pub exclusive: Vec<Turn>,
    /// Turns where speakers may overlap.
    pub overlapping: Vec<Turn>,
    /// Centroids keyed by label; a speaker may have none. Empty unless requested.
    pub centroids: Vec<Centroid>,
    /// Distinct speakers in the exclusive turns.
    pub num_speakers: u32,
    /// The RTTM text.
    pub rttm: String,
    /// Gender per label, when requested and available.
    pub gender: Option<Vec<(SpeakerLabel, Gender)>>,
    /// Time per phase.
    pub timings: DiarTimings,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn label_round_trips_its_index() {
        for i in [0, 1, 9, 10, 99, 100] {
            assert_eq!(SpeakerLabel::from_index(i).index(), Some(i));
        }
        assert_eq!(SpeakerLabel::from_index(3).as_str(), "SPEAKER_03");
        assert_eq!(SpeakerLabel::new("alice").index(), None);
        assert_eq!(SpeakerLabel::new("SPEAKER_x").index(), None);
    }
}
