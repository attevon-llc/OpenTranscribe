//! Energy-gate endpointer for the S6b re-decode prototype: speech ends after a run of quiet
//! 30 ms frames (600 ms in the plan) that follows speech.
//!
//! Stand-in for a Silero VAD endpointer (scriptrs exposes Silero only inside its long-form
//! planner, not as a streaming API), so S6b measures the re-decode loop, not VAD quality.

use crate::audio::SAMPLE_RATE;

const FRAME: usize = SAMPLE_RATE as usize * 30 / 1000;

/// Streaming endpointer state.
#[derive(Debug, Clone)]
pub struct Endpointer {
    threshold_db: f32,
    hangover_frames: usize,
    carry: Vec<f32>,
    quiet_run: usize,
    speech_seen: bool,
}

impl Endpointer {
    /// `threshold_db`: frame RMS in dBFS above which a frame counts as speech.
    /// `silence_s`: quiet time after speech that ends an utterance.
    #[must_use]
    pub fn new(threshold_db: f32, silence_s: f64) -> Self {
        Self {
            threshold_db,
            hangover_frames: (silence_s * 1000.0 / 30.0).ceil() as usize,
            carry: Vec::new(),
            quiet_run: 0,
            speech_seen: false,
        }
    }

    /// Whether any speech frame arrived since the last endpoint.
    #[must_use]
    pub fn has_speech(&self) -> bool {
        self.speech_seen
    }

    /// Feeds samples; returns true when an utterance just ended. State resets on an endpoint.
    pub fn update(&mut self, samples: &[f32]) -> bool {
        self.carry.extend_from_slice(samples);
        let mut ended = false;
        while self.carry.len() >= FRAME {
            let frame: Vec<f32> = self.carry.drain(..FRAME).collect();
            let rms = (frame.iter().map(|s| s * s).sum::<f32>() / FRAME as f32).sqrt();
            let db = 20.0 * rms.max(1e-9).log10();
            if db > self.threshold_db {
                self.speech_seen = true;
                self.quiet_run = 0;
            } else if self.speech_seen {
                self.quiet_run += 1;
                if self.quiet_run >= self.hangover_frames {
                    self.speech_seen = false;
                    self.quiet_run = 0;
                    ended = true;
                }
            }
        }
        ended
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn speech(seconds: f64) -> Vec<f32> {
        (0..(seconds * f64::from(SAMPLE_RATE)) as usize)
            .map(|i| 0.3 * (i as f32 * 0.2).sin())
            .collect()
    }

    fn silence(seconds: f64) -> Vec<f32> {
        vec![0.0; (seconds * f64::from(SAMPLE_RATE)) as usize]
    }

    #[test]
    fn silence_shorter_than_the_hangover_does_not_end_the_utterance() {
        let mut ep = Endpointer::new(-45.0, 0.6);
        assert!(!ep.update(&speech(1.0)));
        assert!(ep.has_speech());
        assert!(!ep.update(&silence(0.5)));
    }

    #[test]
    fn silence_past_the_hangover_ends_it_once_and_resets() {
        let mut ep = Endpointer::new(-45.0, 0.6);
        ep.update(&speech(1.0));
        assert!(ep.update(&silence(0.7)));
        assert!(!ep.has_speech());
        assert!(
            !ep.update(&silence(2.0)),
            "silence alone never ends an utterance"
        );
        ep.update(&speech(0.5));
        assert!(ep.update(&silence(0.7)), "a second utterance ends too");
    }

    #[test]
    fn frames_split_across_updates_are_carried() {
        let mut whole = Endpointer::new(-45.0, 0.6);
        whole.update(&speech(1.0));
        let mut split = whole.clone();
        let quiet = silence(0.7);
        assert!(whole.update(&quiet));
        let (a, b) = quiet.split_at(1001);
        assert!(!split.update(a));
        assert!(
            split.update(b),
            "odd-sized pieces end at the same point as one piece"
        );
    }
}
