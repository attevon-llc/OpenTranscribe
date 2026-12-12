//! [`VadModel`]: a speech classifier over 512-sample frames with recurrent state.

use std::time::Duration;

use crate::error::VadError;

/// A frame classifier with state carried from one call to the next (Silero's LSTM state and
/// its 64-sample context). One instance scans one recording at a time; CPU-bound and blocking,
/// so callers run it on a blocking pool, never on a tokio worker.
pub trait VadModel: Send {
    /// Classifies `pcm`, a whole number of consecutive 512-sample frames following the frames of
    /// the previous call, and returns one speech probability per frame.
    ///
    /// # Errors
    ///
    /// [`VadError::PartialFrame`] when `pcm.len()` is not a multiple of 512;
    /// [`VadError::Runtime`] when the model call fails.
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError>;

    /// Forgets the state, ready for another recording.
    fn reset(&mut self);

    /// CPU time the pushes used since the last call, every thread's that worked on them; zero for
    /// a model that does not count it.
    fn take_cpu_time(&mut self) -> Duration {
        Duration::ZERO
    }
}

impl<M: VadModel + ?Sized> VadModel for Box<M> {
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
        (**self).push(pcm)
    }

    fn reset(&mut self) {
        (**self).reset();
    }

    fn take_cpu_time(&mut self) -> Duration {
        (**self).take_cpu_time()
    }
}
