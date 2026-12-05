//! [`VadFrames`]: the speech probability stream of one recording, one value per 512 samples.

use std::ops::Range;

/// Samples per VAD frame at 16 kHz (32 ms): Silero's window, and faster-whisper's.
pub const FRAME_SAMPLES: u64 = 512;

/// The sample rate every engine stage works in.
pub const SAMPLE_RATE: u32 = 16_000;

/// Speech probabilities of one recording, appended as the scan advances.
///
/// Frame `i` covers samples `i * 512 .. (i + 1) * 512` of the original timeline. The last frame
/// of a finished recording is zero-padded, so [`scanned_samples`](Self::scanned_samples) can
/// exceed [`audio_samples`](Self::audio_samples); time limits use the latter.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct VadFrames {
    probs: Vec<f32>,
    audio_samples: u64,
    complete: bool,
}

impl VadFrames {
    /// Frames built from known parts: a recorded probability array, or a prefix of one for a
    /// planner test. `audio_samples` is the recording's length so far, unpadded.
    #[must_use]
    pub fn from_parts(probs: Vec<f32>, audio_samples: u64, complete: bool) -> Self {
        Self {
            probs,
            audio_samples,
            complete,
        }
    }

    /// Appends the probabilities of whole frames and the samples they consumed.
    pub(crate) fn extend(&mut self, probs: &[f32], audio_samples: u64) {
        self.probs.extend_from_slice(probs);
        self.audio_samples += audio_samples;
    }

    /// Marks the recording as fully scanned.
    pub(crate) fn mark_complete(&mut self) {
        self.complete = true;
    }

    /// One probability per frame, in [0, 1].
    #[must_use]
    pub fn probs(&self) -> &[f32] {
        &self.probs
    }

    /// Number of frames scanned.
    #[must_use]
    pub fn len(&self) -> usize {
        self.probs.len()
    }

    /// Whether no frame has been scanned.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.probs.is_empty()
    }

    /// Recording samples the scan has consumed (no padding).
    #[must_use]
    pub fn audio_samples(&self) -> u64 {
        self.audio_samples
    }

    /// Samples covered by the frames, the padded tail included.
    #[must_use]
    pub fn scanned_samples(&self) -> u64 {
        self.probs.len() as u64 * FRAME_SAMPLES
    }

    /// Whether the whole recording has been scanned; no frame will follow.
    #[must_use]
    pub fn is_complete(&self) -> bool {
        self.complete
    }

    /// The samples frame `index` covers.
    #[must_use]
    pub fn frame_range(index: usize) -> Range<u64> {
        let start = index as u64 * FRAME_SAMPLES;
        start..start + FRAME_SAMPLES
    }
}
