//! Session time and the client clock offset behind `ot_engine_live_ingress_seconds`.
//!
//! The ingress metric is "ring write time − (`send_unix_us` + clock offset)". The server sees
//! the client's `clock` probes as one-way samples `d = t1 − t0 = offset + one-way delay`, and
//! it measures the round trip itself with the WebSocket Pings it sends every 10 s. Taking the
//! minimum of each (the NTP rule: the least-delayed sample is the least wrong, RFC 5905 §10)
//! and assuming a symmetric path gives `offset ≈ min(d) − min(rtt) / 2`.

use crate::protocol::SAMPLE_RATE;

/// A point in the session, counted in samples since the session's sample 0.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Default)]
pub struct SessionTime(pub u64);

impl SessionTime {
    /// The time of an absolute sample index.
    #[must_use]
    pub const fn from_sample(index: u64) -> Self {
        Self(index)
    }

    /// Seconds since the session's sample 0.
    #[must_use]
    pub fn seconds(self) -> f64 {
        // Exact for every session shorter than 2^53 samples (about 17,800 years).
        #[expect(clippy::cast_precision_loss, reason = "exact below 2^53 samples")]
        let s = self.0 as f64;
        s / f64::from(SAMPLE_RATE)
    }

    /// The sample index at `seconds` (rounded down; negative is 0).
    #[must_use]
    pub fn from_seconds(seconds: f64) -> Self {
        let samples = (seconds.max(0.0) * f64::from(SAMPLE_RATE)).floor();
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "non-negative and floored; saturates above u64::MAX"
        )]
        let n = samples as u64;
        Self(n)
    }
}

/// Estimates the offset between the client's clock and the server's, both Unix µs.
#[derive(Debug, Clone, Copy, Default)]
pub(crate) struct ClockEstimator {
    min_one_way_us: Option<i64>,
    min_rtt_us: Option<u64>,
}

impl ClockEstimator {
    /// Records a client `clock` probe: sent at `t0_us` (client clock), received at `t1_us`.
    pub(crate) fn observe_probe(&mut self, t0_us: u64, t1_us: u64) {
        let d = signed(t1_us) - signed(t0_us);
        self.min_one_way_us = Some(self.min_one_way_us.map_or(d, |m| m.min(d)));
    }

    /// Records a Ping round trip measured by the server.
    pub(crate) fn observe_rtt(&mut self, rtt_us: u64) {
        self.min_rtt_us = Some(self.min_rtt_us.map_or(rtt_us, |m| m.min(rtt_us)));
    }

    /// Server clock minus client clock, µs; `None` until a probe was seen. Without a Ping yet
    /// the round trip counts as zero, which overstates the offset by the one-way delay.
    #[must_use]
    pub(crate) fn offset_us(&self) -> Option<i64> {
        let half_rtt = self.min_rtt_us.map_or(0, |r| signed(r) / 2);
        self.min_one_way_us.map(|d| d - half_rtt)
    }

    /// Transport time of an audio frame sent at `send_unix_us` (client clock) and written to
    /// the ring at `arrival_unix_us` (server clock), seconds; `None` before the first probe.
    #[must_use]
    pub(crate) fn ingress_seconds(&self, send_unix_us: u64, arrival_unix_us: u64) -> Option<f64> {
        let offset = self.offset_us()?;
        let us = signed(arrival_unix_us) - (signed(send_unix_us) + offset);
        #[expect(clippy::cast_precision_loss, reason = "µs spans far below 2^53")]
        let secs = us.max(0) as f64 / 1e6;
        Some(secs)
    }
}

fn signed(us: u64) -> i64 {
    i64::try_from(us).unwrap_or(i64::MAX)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn offset_uses_the_least_delayed_probe_and_half_the_least_rtt() {
        let mut c = ClockEstimator::default();
        assert_eq!(c.ingress_seconds(0, 10), None);
        // Client clock 1 s behind the server; one-way delays 30 ms and 10 ms.
        c.observe_probe(5_000_000, 6_030_000);
        c.observe_probe(7_000_000, 8_010_000);
        c.observe_rtt(20_000);
        c.observe_rtt(50_000);
        assert_eq!(c.offset_us(), Some(1_000_000));
        // A frame sent at client 9.000 s arriving at server 10.015 s took 15 ms.
        let got = c.ingress_seconds(9_000_000, 10_015_000).unwrap_or(f64::NAN);
        assert!((got - 0.015).abs() < 1e-9, "{got}");
    }

    #[test]
    fn session_time_round_trips_seconds() {
        let t = SessionTime::from_seconds(1.5);
        assert_eq!(t, SessionTime(24_000));
        assert!((t.seconds() - 1.5).abs() < f64::EPSILON);
    }
}
