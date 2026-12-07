//! Admission classes, fairness keys and the audio-second unit every budget is counted in.

use std::fmt;

/// Admission order, highest first [MP §3.5]. `Live` is never a job priority.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Class {
    /// Live sessions (Wave 4); never a batch job's class.
    Live,
    /// A person is waiting for the result.
    Interactive,
    /// Ordinary batch work.
    Bulk,
    /// Migrations, re-embeds, model loads, the tuner. Guaranteed a minimum share.
    Backfill,
}

impl Class {
    /// Every class, highest priority first. The order is the pop order.
    pub const ALL: [Self; 4] = [Self::Live, Self::Interactive, Self::Bulk, Self::Backfill];

    /// Index into per-class arrays (`ALL[c.index()] == c`).
    #[must_use]
    pub const fn index(self) -> usize {
        match self {
            Self::Live => 0,
            Self::Interactive => 1,
            Self::Bulk => 2,
            Self::Backfill => 3,
        }
    }

    /// The label value used in metrics and in `CapacityResponse.queue_depth`.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Live => "live",
            Self::Interactive => "interactive",
            Self::Bulk => "bulk",
            Self::Backfill => "backfill",
        }
    }
}

impl fmt::Display for Class {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Opaque round-robin key inside a class (an HMAC of the owner; the engine never interprets it).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
pub struct FairnessKey(pub [u8; 16]);

impl FairnessKey {
    /// Reads a key from the wire: empty means the shared default key; otherwise exactly 16
    /// bytes. `None` for any other length, which the caller refuses as an invalid argument.
    #[must_use]
    pub fn from_wire(bytes: &[u8]) -> Option<Self> {
        if bytes.is_empty() {
            return Some(Self::default());
        }
        <[u8; 16]>::try_from(bytes).ok().map(Self)
    }
}

/// Seconds of audio: the unit of the admission budget and of every queue cost.
#[derive(Debug, Clone, Copy, PartialEq, PartialOrd, Default)]
pub struct AudioSeconds(pub f64);

impl AudioSeconds {
    /// The value, clamped to a finite, non-negative number (a NaN or negative cost is zero).
    #[must_use]
    pub fn sanitized(self) -> f64 {
        if self.0.is_finite() && self.0 > 0.0 {
            self.0
        } else {
            0.0
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn index_matches_all_order() {
        for (i, c) in Class::ALL.iter().enumerate() {
            assert_eq!(c.index(), i);
        }
    }

    #[test]
    fn fairness_key_from_wire() {
        assert_eq!(FairnessKey::from_wire(&[]), Some(FairnessKey::default()));
        assert_eq!(FairnessKey::from_wire(&[7; 16]), Some(FairnessKey([7; 16])));
        assert_eq!(FairnessKey::from_wire(&[1; 15]), None);
        assert_eq!(FairnessKey::from_wire(&[1; 17]), None);
    }

    #[test]
    fn audio_seconds_sanitized() {
        assert!((AudioSeconds(f64::NAN).sanitized()).abs() < f64::EPSILON);
        assert!((AudioSeconds(-3.0).sanitized()).abs() < f64::EPSILON);
        assert!((AudioSeconds(2.5).sanitized() - 2.5).abs() < f64::EPSILON);
    }
}
