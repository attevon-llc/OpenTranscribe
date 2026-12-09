//! When the streaming engine's thread calls `process`: as soon as a chunk is complete, after a
//! short batching window, instead of on a free-running timer.
//!
//! A timer of one chunk length makes every complete chunk wait for the next turn of the timer
//! (half a chunk on average: 280 ms at the shipped 560 ms chunks) on top of the time the chunk
//! took to fill. Here each stream counts the audio pushed into it ([`ChunkClock`]) and is
//! *ready* once its next chunk is complete. The thread runs `process` when the oldest ready
//! chunk has waited `batch_window` (so streams that complete a few milliseconds apart share one
//! call), or at once when every open stream is ready (there is nothing to wait for). This is
//! the dynamic batcher's `max_queue_delay` (Triton: "the maximum time the scheduler will delay a
//! request to allow other requests to join the dynamic batch") and sherpa-onnx's "decode a
//! stream once it is ready". The chunk length is kept only as an upper bound: a stream that
//! took audio but never counted as ready is processed one chunk length after the last call.
//!
//! Docs: <https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/batcher.html#delayed-batching>,
//! <https://github.com/k2-fsa/sherpa-onnx/blob/master/sherpa-onnx/csrc/online-recognizer-transducer-impl.h>.

use std::time::{Duration, Instant};

/// The tick thread's timing (`[live.streaming] batch_window_ms`, `tick_deadline_ms`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TickTiming {
    /// How long the oldest complete chunk may wait for other streams' chunks to share its call;
    /// zero runs every complete chunk at once.
    pub batch_window: Duration,
    /// How long one round of the tick thread (feed, `process`, answer) may take before the
    /// sessions waiting on it are told their partials are late (`degraded`).
    pub deadline: Duration,
}

impl Default for TickTiming {
    /// The shipped values: 40 ms and 2 s.
    fn default() -> Self {
        Self {
            batch_window: Duration::from_millis(40),
            deadline: Duration::from_secs(2),
        }
    }
}

/// Counts the samples pushed into one stream and says when its next chunk is complete.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct ChunkClock {
    chunk: u64,
    lead: u64,
    /// Samples pushed into the current stream.
    fed: u64,
    /// Chunks of the current stream a `process` call has already been given.
    given: u64,
}

impl ChunkClock {
    /// A clock for chunks of `chunk` samples, the `k`-th (from 1) complete once
    /// `k * chunk - lead` samples have arrived ([`super::streaming::StreamingBackend::ready_lead_samples`]).
    pub(crate) fn new(chunk: usize, lead: usize) -> Self {
        let chunk = u64::try_from(chunk.max(1)).unwrap_or(u64::MAX);
        let lead = u64::try_from(lead).unwrap_or(0).min(chunk - 1);
        Self {
            chunk,
            lead,
            fed: 0,
            given: 0,
        }
    }

    /// `samples` more were pushed.
    pub(crate) fn fed(&mut self, samples: usize) {
        self.fed = self
            .fed
            .saturating_add(u64::try_from(samples).unwrap_or(u64::MAX));
    }

    /// Whether a chunk not yet given to `process` is complete.
    pub(crate) fn ready(&self) -> bool {
        self.fed.saturating_add(self.lead)
            >= self.given.saturating_add(1).saturating_mul(self.chunk)
    }

    /// A `process` call took every complete chunk.
    pub(crate) fn processed(&mut self) {
        self.given = self.fed.saturating_add(self.lead) / self.chunk;
    }

    /// The stream ended; the next one starts from nothing.
    pub(crate) fn restart(&mut self) {
        self.fed = 0;
        self.given = 0;
    }
}

/// What the streams of one lane hold between two `process` calls.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub(crate) struct Pending {
    /// When the earliest chunk (or stream end) not yet processed became ready.
    pub(crate) oldest_ready: Option<Instant>,
    /// Every open stream is ready.
    pub(crate) all_ready: bool,
    /// Some stream took audio since the last call.
    pub(crate) fed: bool,
}

/// What the tick thread does next.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Next {
    /// Call `process` now.
    Run,
    /// Sleep until this instant, or until a session posts audio.
    Until(Instant),
    /// Nothing is pending: sleep until a session posts audio (at most `bound`, then look again).
    Idle,
}

/// The rule of the module docs.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Trigger {
    window: Duration,
    /// One chunk length: the most a stream that took audio waits after the last call.
    bound: Duration,
}

impl Trigger {
    pub(crate) fn new(window: Duration, bound: Duration) -> Self {
        Self {
            window: window.min(bound),
            bound,
        }
    }

    /// What to do at `now`, the last call having started at `last_run`.
    pub(crate) fn next(&self, now: Instant, last_run: Instant, pending: &Pending) -> Next {
        let bounded = last_run + self.bound;
        let due = match (pending.oldest_ready, pending.fed) {
            (Some(_), _) if pending.all_ready => return Next::Run,
            (Some(ready), _) => (ready + self.window).min(bounded),
            (None, true) => bounded,
            (None, false) => return Next::Idle,
        };
        if now >= due {
            Next::Run
        } else {
            Next::Until(due)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const CHUNK: usize = 8_960;

    #[test]
    fn a_chunk_is_ready_once_its_samples_less_the_lead_have_arrived() {
        let mut c = ChunkClock::new(CHUNK, 1_000);
        c.fed(CHUNK - 1_001);
        assert!(!c.ready());
        c.fed(1);
        assert!(c.ready());
        c.processed();
        assert!(!c.ready());
        c.fed(CHUNK);
        assert!(c.ready(), "the second chunk at 2 * chunk - lead");
        // Two chunks behind: one call takes both.
        c.fed(CHUNK);
        c.processed();
        assert!(!c.ready());
        c.restart();
        assert!(!c.ready());
        c.fed(CHUNK);
        assert!(c.ready(), "a new stream counts from its own start");
    }

    fn pending(ready_ms: Option<u64>, all: bool, fed: bool, t0: Instant) -> Pending {
        Pending {
            oldest_ready: ready_ms.map(|ms| t0 + Duration::from_millis(ms)),
            all_ready: all,
            fed,
        }
    }

    #[test]
    fn the_oldest_ready_chunk_waits_the_window_unless_every_stream_is_ready() {
        let t0 = Instant::now();
        let t = Trigger::new(Duration::from_millis(40), Duration::from_millis(560));
        let ms = |n| t0 + Duration::from_millis(n);
        // A chunk complete at 100 ms is processed by 140 ms.
        let p = pending(Some(100), false, true, t0);
        assert_eq!(t.next(ms(100), t0, &p), Next::Until(ms(140)));
        assert_eq!(t.next(ms(140), t0, &p), Next::Run);
        // With every open stream ready there is nothing to wait for.
        assert_eq!(
            t.next(ms(100), t0, &pending(Some(100), true, true, t0)),
            Next::Run
        );
        // A zero window runs a complete chunk at once.
        let now = Trigger::new(Duration::ZERO, Duration::from_millis(560));
        assert_eq!(now.next(ms(100), t0, &p), Next::Run);
        // Audio that never counted as ready waits at most one chunk length after the last call.
        assert_eq!(
            t.next(ms(10), t0, &pending(None, false, true, t0)),
            Next::Until(ms(560))
        );
        assert_eq!(
            t.next(ms(560), t0, &pending(None, false, true, t0)),
            Next::Run
        );
        assert_eq!(
            t.next(ms(10), t0, &pending(None, false, false, t0)),
            Next::Idle
        );
    }

    /// 32 streams at random phases, 20 ms frames, 200 chunk periods: every complete chunk runs
    /// within the window of completing, and the calls per chunk period stay at or under
    /// chunk / window.
    #[test]
    fn many_streams_at_random_phases_share_calls_and_each_waits_at_most_the_window() {
        let window = Duration::from_millis(40);
        let chunk = Duration::from_millis(560);
        let trigger = Trigger::new(window, chunk);
        let frame = 320_usize; // 20 ms
        let frames_per_chunk = CHUNK / frame;
        // Each stream starts at a random ms of the first chunk period. A fixed linear
        // congruential sequence: the phases are random but the test is not.
        let mut seed = 0x2545_f491_u64;
        let phases: Vec<usize> = (0..32)
            .map(|_| {
                seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1);
                usize::try_from(seed >> 33).unwrap_or(0) % 560
            })
            .collect();
        let t0 = Instant::now();
        let mut clocks = vec![ChunkClock::new(CHUNK, 0); phases.len()];
        let mut ready_at: Vec<Option<Instant>> = vec![None; phases.len()];
        let (mut calls, mut last_run, mut worst) = (0_u32, t0, Duration::ZERO);
        let periods = 200;
        // Time advances in 1 ms steps; each stream's frame lands at its phase within each frame.
        let step = Duration::from_millis(1);
        let total_ms = u64::try_from(periods * frames_per_chunk * 20).unwrap_or(0);
        for ms in 0..total_ms {
            let now = t0 + step * u32::try_from(ms).unwrap_or(0);
            for (i, &phase) in phases.iter().enumerate() {
                let tick = usize::try_from(ms).unwrap_or(0);
                if tick >= phase && (tick - phase) % 20 == 0 {
                    clocks[i].fed(frame);
                    if clocks[i].ready() && ready_at[i].is_none() {
                        ready_at[i] = Some(now);
                    }
                }
            }
            let p = Pending {
                oldest_ready: ready_at.iter().flatten().min().copied(),
                all_ready: ready_at.iter().all(Option::is_some),
                fed: true,
            };
            if trigger.next(now, last_run, &p) == Next::Run {
                calls += 1;
                last_run = now;
                for (clock, at) in clocks.iter_mut().zip(ready_at.iter_mut()) {
                    if let Some(at) = at.take() {
                        worst = worst.max(now - at);
                    }
                    clock.processed();
                }
            }
        }
        assert!(worst <= window, "a complete chunk waited {worst:?}");
        let per_period = f64::from(calls) / f64::from(u32::try_from(periods).unwrap_or(1));
        let most = chunk.as_secs_f64() / window.as_secs_f64();
        assert!(per_period <= most, "{per_period} calls per chunk period");
        assert!(
            per_period > 1.0,
            "the streams do not all wait for one call: {per_period}"
        );
    }
}
