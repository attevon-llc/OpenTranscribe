//! [`VadScan`]: feeds a recording to a [`VadModel`] block by block as the spool grows.

use ot_engine_audio::spool::PcmRead;

use crate::error::VadError;
use crate::frames::{FRAME_SAMPLES, VadFrames};
use crate::model::VadModel;

/// Frames read per model call when the caller does not choose: 2048 frames is 65.5 s of audio
/// and a 4 MiB read buffer.
pub const DEFAULT_BLOCK_FRAMES: usize = 2048;

/// The scan of one recording: reads whole frames below the writer's watermark into one reused
/// buffer, classifies them and appends the probabilities to its [`VadFrames`].
///
/// The end of the recording is padded the way faster-whisper 1.2.1 pads it before its own scan
/// (`np.pad(audio, (0, 512 - len % 512))`): the partial last frame is completed with zeros, and a
/// recording whose length is a whole number of frames gets one extra all-zero frame. Whisper's
/// planner applies faster-whisper's rules to these frames, so the frame count has to match.
///
/// Blocking (file reads and model calls): run it on a blocking pool.
pub struct VadScan<M> {
    model: M,
    frames: VadFrames,
    buf: Vec<f32>,
    block_frames: usize,
}

impl<M> std::fmt::Debug for VadScan<M> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("VadScan")
            .field("block_frames", &self.block_frames)
            .field("buffered", &self.buf.len())
            .finish_non_exhaustive()
    }
}

impl<M: VadModel> VadScan<M> {
    /// A scan reading up to `block_frames` frames (at least 1) per model call.
    pub fn new(model: M, block_frames: usize) -> Self {
        Self {
            model,
            frames: VadFrames::default(),
            buf: Vec::new(),
            block_frames: block_frames.max(1),
        }
    }

    /// The probabilities so far.
    pub fn frames(&self) -> &VadFrames {
        &self.frames
    }

    /// Whether the whole recording has been scanned.
    pub fn is_finished(&self) -> bool {
        self.frames.is_complete()
    }

    /// Scans every whole frame now readable from `pcm`, and the padded tail once the writer has
    /// finished. Returns the number of frames added; 0 means "wait for the writer" (or done).
    ///
    /// # Errors
    ///
    /// [`VadError::Pcm`] when a read fails; the model's error when a call fails.
    pub fn advance(&mut self, pcm: &dyn PcmRead) -> Result<usize, VadError> {
        let mut added = 0;
        while !self.frames.is_complete() {
            let n = self.step(pcm)?;
            if n == 0 {
                break;
            }
            added += n;
        }
        Ok(added)
    }

    /// One block of [`advance`](Self::advance): at most `block_frames` whole frames now readable
    /// from `pcm`, or the padded tail once the writer has finished and no whole frame is left.
    /// Returns the number of frames added; 0 means "wait for the writer" (or done). A caller that
    /// acts on the frames as they grow (the window planner) sees every block this way, where
    /// `advance` would hand it everything readable at once.
    ///
    /// # Errors
    ///
    /// As [`advance`](Self::advance).
    pub fn step(&mut self, pcm: &dyn PcmRead) -> Result<usize, VadError> {
        if self.frames.is_complete() {
            return Ok(0);
        }
        // Read completeness before the watermark: once complete, the watermark is final.
        let complete = pcm.is_complete();
        let watermark = pcm.watermark();
        let pos = self.frames.audio_samples();
        let whole = (watermark.saturating_sub(pos) / FRAME_SAMPLES) as usize;
        let n = whole.min(self.block_frames);
        if n > 0 {
            let samples = n as u64 * FRAME_SAMPLES;
            self.buf.resize(n * FRAME_SAMPLES as usize, 0.0);
            pcm.read_f32(pos..pos + samples, &mut self.buf)?;
            let probs = self.model.push(&self.buf)?;
            self.frames.extend(probs, samples);
            return Ok(n);
        }
        if !complete {
            return Ok(0);
        }
        let rest = watermark.saturating_sub(pos);
        let rest_len = rest as usize;
        self.buf.clear();
        self.buf.resize(FRAME_SAMPLES as usize, 0.0);
        pcm.read_f32(pos..pos + rest, &mut self.buf[..rest_len])?;
        let probs = self.model.push(&self.buf)?;
        self.frames.extend(probs, rest);
        self.frames.mark_complete();
        Ok(1)
    }

    /// The model's CPU time since the last call ([`VadModel::take_cpu_time`]).
    pub fn take_cpu_time(&mut self) -> std::time::Duration {
        self.model.take_cpu_time()
    }

    /// The finished frames and the model, ready for the next recording.
    pub fn into_parts(mut self) -> (VadFrames, M) {
        self.model.reset();
        (self.frames, self.model)
    }
}
