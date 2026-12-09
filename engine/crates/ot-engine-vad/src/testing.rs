//! Scripted VAD models (feature `test-fakes`) for tests and for the offline per-file example.

use crate::error::VadError;
use crate::frames::FRAME_SAMPLES;
use crate::model::VadModel;

const FRAME: usize = FRAME_SAMPLES as usize;

/// Answers recorded probabilities in order (0 once they run out) and remembers what it was fed.
#[derive(Debug, Clone, Default)]
pub struct ScriptedVad {
    script: Vec<f32>,
    out: Vec<f32>,
    /// Frames pushed so far.
    pub frames_seen: usize,
    /// Samples of the last frame pushed.
    pub last_frame: Vec<f32>,
    /// Sizes, in frames, of each `push` call.
    pub calls: Vec<usize>,
}

impl ScriptedVad {
    /// A model answering `script`.
    #[must_use]
    pub fn new(script: Vec<f32>) -> Self {
        Self {
            script,
            ..Self::default()
        }
    }
}

impl VadModel for ScriptedVad {
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
        if !pcm.len().is_multiple_of(FRAME) {
            return Err(VadError::PartialFrame(pcm.len()));
        }
        let n = pcm.len() / FRAME;
        self.out.clear();
        for i in 0..n {
            let p = self
                .script
                .get(self.frames_seen + i)
                .copied()
                .unwrap_or(0.0);
            self.out.push(p);
        }
        self.frames_seen += n;
        self.calls.push(n);
        if let Some(last) = pcm.chunks_exact(FRAME).last() {
            self.last_frame = last.to_vec();
        }
        Ok(&self.out)
    }

    fn reset(&mut self) {
        self.frames_seen = 0;
    }
}

/// A recurrent model: every probability depends on all the frames before it (an exponential
/// average of the frame's loudness, clamped to [0, 1]), so a scan that skipped, repeated or
/// reordered a frame, or fed the frames in blocks that change the order, changes the bits.
#[derive(Debug, Default)]
pub struct RecurrentVad {
    state: f32,
    out: Vec<f32>,
}

impl VadModel for RecurrentVad {
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
        if !pcm.len().is_multiple_of(FRAME) {
            return Err(VadError::PartialFrame(pcm.len()));
        }
        self.out.clear();
        for frame in pcm.chunks_exact(FRAME) {
            let mean = frame.iter().map(|x| x.abs()).sum::<f32>() / FRAME as f32;
            self.state = 0.5 * self.state + 0.5 * (mean * 8.0).min(1.0);
            self.out.push(self.state);
        }
        Ok(&self.out)
    }

    fn reset(&mut self) {
        self.state = 0.0;
    }
}

/// A crude energy detector: the frame's RMS over `full_scale_rms`, clamped to [0, 1]. Only for
/// fakes and the offline example; never a production VAD.
#[derive(Debug, Clone)]
pub struct EnergyVad {
    full_scale_rms: f32,
    out: Vec<f32>,
}

impl EnergyVad {
    /// A detector reaching probability 1 at `full_scale_rms`.
    #[must_use]
    pub fn new(full_scale_rms: f32) -> Self {
        Self {
            full_scale_rms: full_scale_rms.max(f32::EPSILON),
            out: Vec::new(),
        }
    }
}

impl VadModel for EnergyVad {
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
        if !pcm.len().is_multiple_of(FRAME) {
            return Err(VadError::PartialFrame(pcm.len()));
        }
        self.out.clear();
        for frame in pcm.chunks_exact(FRAME) {
            let mean_square = frame.iter().map(|x| x * x).sum::<f32>() / FRAME as f32;
            self.out
                .push((mean_square.sqrt() / self.full_scale_rms).clamp(0.0, 1.0));
        }
        Ok(&self.out)
    }

    fn reset(&mut self) {}
}
