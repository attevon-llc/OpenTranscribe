//! A host lane's stepper that ticks the device thread's [`Progress`] after each unit of work it
//! finishes: a window encoded, a decoder step of the lane's rows. These are the CPU frame's
//! longest indivisible pieces, so the watchdog (`resident`, "The watchdog") sees a slow CPU step
//! advance instead of reading it as a hang.

use ot_whisper::lane::LaneError;
use ot_whisper::lane::host::{RowOut, RowStep, RowStepper};

use super::resident::Progress;

/// `S`, ticking `progress` after each encode and each step.
#[derive(Debug)]
pub(crate) struct Ticking<S> {
    stepper: S,
    progress: Progress,
}

impl<S> Ticking<S> {
    pub(crate) fn new(stepper: S, progress: Progress) -> Self {
        Self { stepper, progress }
    }

    fn ticked<T>(&self, done: Result<T, LaneError>) -> Result<T, LaneError> {
        if done.is_ok() {
            self.progress.tick();
        }
        done
    }
}

impl<S: RowStepper> RowStepper for Ticking<S> {
    type Window = S::Window;

    fn encode(&mut self, features: &[f32]) -> Result<Self::Window, LaneError> {
        let done = self.stepper.encode(features);
        self.ticked(done)
    }

    fn mel_bins(&self) -> Option<usize> {
        self.stepper.mel_bins()
    }

    fn step(
        &mut self,
        window: &Self::Window,
        row: usize,
        token: u32,
        hist: &[i32],
    ) -> Result<Vec<f32>, LaneError> {
        let done = self.stepper.step(window, row, token, hist);
        self.ticked(done)
    }

    fn step_capture(
        &mut self,
        window: &Self::Window,
        row: usize,
        token: u32,
        hist: &[i32],
    ) -> Result<(Vec<f32>, Vec<Vec<f32>>), LaneError> {
        let done = self.stepper.step_capture(window, row, token, hist);
        self.ticked(done)
    }

    fn step_rows(&mut self, rows: &[RowStep<'_, Self::Window>]) -> Result<Vec<RowOut>, LaneError> {
        let done = self.stepper.step_rows(rows);
        self.ticked(done)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Encodes and steps; cannot capture.
    struct Plain;

    impl RowStepper for Plain {
        type Window = ();

        fn encode(&mut self, _features: &[f32]) -> Result<(), LaneError> {
            Ok(())
        }

        fn step(
            &mut self,
            (): &(),
            _row: usize,
            _t: u32,
            _h: &[i32],
        ) -> Result<Vec<f32>, LaneError> {
            Ok(vec![0.0])
        }
    }

    #[test]
    fn each_encode_and_each_step_ticks_and_a_failure_does_not() {
        let progress = Progress::default();
        let mut stepper = Ticking::new(Plain, progress.clone());
        stepper.encode(&[]).unwrap();
        assert_eq!(progress.count(), 1, "an encoded window is progress");
        stepper.step(&(), 0, 1, &[0]).unwrap();
        assert_eq!(progress.count(), 2, "a step is progress");
        let row = RowStep {
            window: &(),
            row: 0,
            token: 1,
            hist: &[0],
            capture: false,
        };
        let rows = [row];
        stepper.step_rows(&rows).unwrap();
        assert_eq!(
            progress.count(),
            3,
            "a step of the lane's rows is one unit, not one per row"
        );
        stepper.step_capture(&(), 0, 1, &[0]).unwrap_err();
        assert_eq!(progress.count(), 3, "an error is not progress");
    }
}
