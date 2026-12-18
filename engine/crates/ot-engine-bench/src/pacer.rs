//! The real-time frame clock of one simulated stream.
//!
//! Frame `n` is due at `start + (n + 1) * frame`, an absolute deadline: the moment its last
//! sample would exist at a live source (a microphone cannot send audio before it is spoken). A loop that sleeps one frame
//! after each send would add the cost of every send to every later frame and drift without bound
//! (a 2 ms send over 10 minutes is half a minute); here a slow send only makes the next frames
//! late by that much and the clock never moves. After a stall the missed frames are sent
//! back-to-back until the stream is on schedule again (the engine accepts audio faster than real
//! time up to its ring), and the frame after that is on its own deadline.
//!
//! Docs: <https://docs.rs/tokio/1.54.1/tokio/time/fn.sleep_until.html>; tokio's `interval` with
//! `MissedTickBehavior::Burst` has the same catch-up, but its first tick is immediate and the
//! deadline arithmetic is hidden, so the schedule is kept explicit here where the log needs it.

use std::time::Duration;

use tokio::time::Instant;

/// Hands out frame slots at their deadlines.
#[derive(Debug)]
pub(crate) struct Pacer {
    start: Instant,
    frame: Duration,
    next: u64,
}

/// One frame's slot.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Slot {
    /// Frame number from 0.
    pub index: u64,
    /// When it was due.
    pub due: Instant,
}

impl Pacer {
    /// A pacer whose audio starts at `start`: frame 0 is due one frame later.
    #[must_use]
    pub(crate) const fn new(start: Instant, frame: Duration) -> Self {
        Self {
            start,
            frame,
            next: 0,
        }
    }

    /// The deadline of frame `index`.
    #[must_use]
    pub(crate) fn deadline(&self, index: u64) -> Instant {
        // `Duration * u32` overflows at 49 days of frames; a session is at most two hours.
        self.start
            + self
                .frame
                .saturating_mul(u32::try_from(index.saturating_add(1)).unwrap_or(u32::MAX))
    }

    /// Waits for the next frame's deadline and returns its slot; returns at once when it is
    /// already late.
    pub(crate) async fn tick(&mut self) -> Slot {
        let index = self.next;
        let due = self.deadline(index);
        tokio::time::sleep_until(due).await;
        self.next += 1;
        Slot { index, due }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FRAME: Duration = Duration::from_millis(40);
    const MINUTES_10: u64 = 15_000;
    /// What sending one frame costs: shorter than a frame, so a correct clock keeps up.
    const SEND_COST: Duration = Duration::from_millis(2);

    /// A frame holds `frame` of audio that a live source captures before it can be sent: frame
    /// `n` (samples `n * frame .. (n + 1) * frame`) is due when its last sample exists. Sending it
    /// at `n * frame` would hand the engine audio a frame before it was spoken.
    #[tokio::test(start_paused = true)]
    async fn frame_n_is_due_once_its_audio_has_been_captured() {
        let start = Instant::now();
        let mut pacer = Pacer::new(start, FRAME);
        assert_eq!(pacer.deadline(0), start + FRAME);
        assert_eq!(pacer.deadline(9), start + FRAME * 10);
        let first = pacer.tick().await;
        assert_eq!((first.index, first.due), (0, start + FRAME));
        assert_eq!(Instant::now(), start + FRAME);
    }

    #[tokio::test(start_paused = true)]
    async fn ten_minutes_of_frames_drift_less_than_5_ms_when_each_send_takes_time() {
        let start = Instant::now();
        let mut pacer = Pacer::new(start, FRAME);
        let mut last = Slot {
            index: 0,
            due: start,
        };
        for _ in 0..MINUTES_10 {
            last = pacer.tick().await;
            tokio::time::sleep(SEND_COST).await;
        }
        let drift = (Instant::now() - start).abs_diff(FRAME * MINUTES_10 as u32 + SEND_COST);
        assert_eq!(last.index, MINUTES_10 - 1);
        assert!(drift < Duration::from_millis(5), "drift {drift:?}");
    }

    /// The control that makes the test above mean something: the naive loop, in the same
    /// harness, drifts by the total cost of its sends.
    #[tokio::test(start_paused = true)]
    async fn a_sleep_one_frame_loop_drifts_by_the_cost_of_every_send() {
        let start = Instant::now();
        for _ in 0..MINUTES_10 {
            tokio::time::sleep(SEND_COST).await;
            tokio::time::sleep(FRAME).await;
        }
        let ideal = FRAME * MINUTES_10 as u32;
        assert!(Instant::now() - start - ideal > Duration::from_secs(25));
    }

    #[tokio::test(start_paused = true)]
    async fn a_300_ms_stall_is_caught_up_and_the_following_frames_are_on_their_own_deadlines() {
        let start = Instant::now();
        let mut pacer = Pacer::new(start, FRAME);
        let mut sent = Vec::new();
        for n in 0..40_u64 {
            let slot = pacer.tick().await;
            sent.push((slot, Instant::now()));
            if n == 9 {
                tokio::time::advance(Duration::from_millis(300)).await;
            }
        }
        // Frames 10..=16 were due during the stall: sent back-to-back right after it.
        for (slot, at) in &sent[10..=16] {
            assert_eq!(
                *at,
                start + Duration::from_millis(40 * 10 + 300),
                "frame {}",
                slot.index
            );
        }
        // From the first frame due after the stall on, each leaves exactly on its deadline.
        for (slot, at) in &sent[18..] {
            assert_eq!(*at, slot.due, "frame {}", slot.index);
        }
    }
}
