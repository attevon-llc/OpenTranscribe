//! The segment plan and the VOD media playlist (plan section 3.5).
//!
//! Every segment is listed up front, as Jellyfin's `GetSegmentLengthsInternal` does: `count =
//! ceil(duration / seg)`, all of length `seg` but the last, which is `duration - (count-1)·seg`.
//! The playlist is written with m3u8-rs: `#EXT-X-VERSION:7` (fMP4 needs 6 or more, RFC 8216
//! section 7), `TARGETDURATION` = `seg` (every rounded `EXTINF` is at most that, section
//! 4.3.3.1), `PLAYLIST-TYPE:VOD`, `INDEPENDENT-SEGMENTS` (every segment starts on a keyframe),
//! `EXT-X-MAP` on the first segment (section 4.3.2.5: it applies to every segment after it) and
//! `ENDLIST`. URIs are relative, so the browser keeps the token path of the playlist.
//!
//! Docs: <https://docs.rs/m3u8-rs/6.0.1/m3u8_rs/struct.MediaPlaylist.html>, RFC 8216.

use std::sync::Arc;

use m3u8_rs::{Map, MediaPlaylist, MediaPlaylistType, MediaSegment};

/// The init segment's URI, relative to the playlist.
pub const INIT_URI: &str = "init.mp4";

/// A media duration that cannot be segmented.
#[derive(Debug, Clone, Copy, PartialEq, thiserror::Error)]
#[error("cannot segment a duration of {duration_s} s into {segment_seconds} s segments")]
pub struct BadDuration {
    /// The probed duration.
    pub duration_s: f64,
    /// The segment length.
    pub segment_seconds: u32,
}

/// Keyframes closer than this to a boundary still belong to the segment it opens.
const BOUNDARY_EPSILON_S: f64 = 1e-3;

/// How a copy rendition is cut: at the keyframes its scan found.
#[derive(Debug, Clone, PartialEq)]
struct CopyLayout {
    /// The first keyframe's time on the source's own timeline: the plan's zero.
    shift_s: f64,
    /// Start of each segment relative to `shift_s`; the first is 0, then strictly increasing.
    starts: Vec<f64>,
    /// `hvc1` for HEVC, which Safari plays only under that sample entry.
    video_tag: Option<&'static str>,
}

/// How a rendition of one file is cut into segments: `ceil(duration / seg)` of `seg` seconds, or,
/// for a copy rendition, at the source's keyframes.
#[derive(Debug, Clone, PartialEq)]
pub struct SegmentPlan {
    duration_s: f64,
    segment_seconds: u32,
    count: u32,
    copy: Option<Arc<CopyLayout>>,
}

impl SegmentPlan {
    /// The plan of a `duration_s` media in `segment_seconds` segments.
    ///
    /// # Errors
    /// [`BadDuration`] for a duration that is not finite and positive, a zero segment length, or
    /// more segments than a `u32` counts.
    pub fn new(duration_s: f64, segment_seconds: u32) -> Result<Self, BadDuration> {
        let bad = BadDuration {
            duration_s,
            segment_seconds,
        };
        if !duration_s.is_finite() || duration_s <= 0.0 || segment_seconds == 0 {
            return Err(bad);
        }
        let count = (duration_s / f64::from(segment_seconds)).ceil();
        if count > f64::from(u32::MAX) {
            return Err(bad);
        }
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "count is a positive whole number at most u32::MAX, checked above"
        )]
        let count = count as u32;
        Ok(Self {
            duration_s,
            segment_seconds,
            count,
            copy: None,
        })
    }

    /// The plan of a copy rendition from the absolute time of each segment's first keyframe
    /// ([`crate::keyframes::KeyframeScan::finish`]). `duration_s` is measured from the first
    /// keyframe's time.
    ///
    /// # Errors
    /// [`BadDuration`] for no boundary, boundaries that do not increase, one at or past the
    /// duration, or more segments than a `u32` counts.
    pub fn from_keyframes(
        duration_s: f64,
        absolute_starts_s: &[f64],
        video_tag: Option<&'static str>,
    ) -> Result<Self, BadDuration> {
        let bad = BadDuration {
            duration_s,
            segment_seconds: 0,
        };
        let Some(&shift_s) = absolute_starts_s.first() else {
            return Err(bad);
        };
        let starts: Vec<f64> = absolute_starts_s.iter().map(|t| t - shift_s).collect();
        let increasing = starts.windows(2).all(|w| w[1] > w[0]);
        let inside = starts.last().is_some_and(|last| *last < duration_s);
        if !duration_s.is_finite() || !increasing || !inside {
            return Err(bad);
        }
        let count = u32::try_from(starts.len()).map_err(|_| bad)?;
        let longest = starts
            .iter()
            .zip(starts.iter().skip(1).chain(std::iter::once(&duration_s)))
            .map(|(a, b)| b - a)
            .fold(0.0, f64::max);
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "the longest segment, a positive number of seconds, rounded up"
        )]
        let target = longest.ceil() as u32;
        Ok(Self {
            duration_s,
            segment_seconds: target.max(1),
            count,
            copy: Some(Arc::new(CopyLayout {
                shift_s,
                starts,
                video_tag,
            })),
        })
    }

    /// Whether this is a copy plan.
    #[must_use]
    pub fn is_copy(&self) -> bool {
        self.copy.is_some()
    }

    /// For a copy plan: where a job that starts at segment `n` seeks to, on the source's timeline
    /// (the keyframe's time; `None` for segment 0, which a job reaches by reading from the
    /// start).
    #[must_use]
    pub fn copy_seek_s(&self, n: u32) -> Option<f64> {
        let copy = self.copy.as_ref()?;
        (n > 0).then(|| copy.shift_s + copy.starts.get(n as usize).copied().unwrap_or_default())
    }

    /// [`Self::copy_seek_s`] in whole milliseconds, as a job spec carries it.
    #[must_use]
    pub fn copy_seek_ms(&self, n: u32) -> Option<u64> {
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "a positive time of at most days, in milliseconds"
        )]
        self.copy_seek_s(n)
            .map(|s| (s * 1000.0).round().max(0.0) as u64)
    }

    /// For a copy plan: seconds to subtract from the source's timeline to get the plan's.
    #[must_use]
    pub fn copy_shift_s(&self) -> Option<f64> {
        self.copy.as_ref().map(|c| c.shift_s)
    }

    /// For a copy plan: the sample-entry tag the video needs, if any.
    #[must_use]
    pub fn copy_video_tag(&self) -> Option<&'static str> {
        self.copy.as_ref().and_then(|c| c.video_tag)
    }

    /// The longest segment, seconds.
    #[must_use]
    pub fn longest_s(&self) -> f64 {
        (0..self.count)
            .filter_map(|n| self.length_s(n))
            .fold(0.0, f64::max)
    }

    /// Number of segments.
    #[must_use]
    pub fn count(&self) -> u32 {
        self.count
    }

    /// Length of one segment, seconds (of a copy plan: the longest, rounded up).
    #[must_use]
    pub fn segment_seconds(&self) -> u32 {
        self.segment_seconds
    }

    /// The media duration, seconds.
    #[must_use]
    pub fn duration_s(&self) -> f64 {
        self.duration_s
    }

    /// Start of segment `n`, seconds (`n·seg`).
    #[must_use]
    pub fn start_s(&self, n: u32) -> f64 {
        match &self.copy {
            Some(c) => c.starts.get(n as usize).copied().unwrap_or(self.duration_s),
            None => f64::from(n) * f64::from(self.segment_seconds),
        }
    }

    /// Length of segment `n`, seconds; `None` past the end.
    #[must_use]
    pub fn length_s(&self, n: u32) -> Option<f64> {
        if n >= self.count {
            return None;
        }
        let end = match &self.copy {
            Some(_) => self.start_s(n + 1).min(self.duration_s),
            None => self.start_s(n) + f64::from(self.segment_seconds),
        };
        Some(end.min(self.duration_s) - self.start_s(n))
    }

    /// The segment a time falls in: `floor(t / seg + ε)`, so a fragment that starts a few
    /// microseconds before a boundary (timescale rounding) lands in the segment it opens.
    /// Clamped to the last segment.
    #[must_use]
    pub fn bin_of(&self, t_s: f64) -> u32 {
        if let Some(c) = &self.copy {
            let at_or_before = c
                .starts
                .partition_point(|start| *start <= t_s + BOUNDARY_EPSILON_S);
            return u32::try_from(at_or_before.saturating_sub(1)).unwrap_or(u32::MAX);
        }
        const EPSILON: f64 = 1e-3;
        let bin = (t_s / f64::from(self.segment_seconds) + EPSILON).floor();
        if bin <= 0.0 {
            return 0;
        }
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "bin is positive and clamped to count - 1 next"
        )]
        let bin = bin.min(f64::from(self.count.saturating_sub(1))) as u32;
        bin
    }

    /// The media playlist.
    #[must_use]
    pub fn render(&self) -> String {
        let segments = (0..self.count)
            .map(|n| MediaSegment {
                uri: format!("seg/{n}.m4s"),
                #[expect(
                    clippy::cast_possible_truncation,
                    reason = "m3u8-rs stores EXTINF as f32; a segment is a few seconds long"
                )]
                duration: self.length_s(n).unwrap_or_default() as f32,
                map: (n == 0).then(|| Map {
                    uri: INIT_URI.to_owned(),
                    ..Map::default()
                }),
                ..MediaSegment::empty()
            })
            .collect();
        let playlist = MediaPlaylist {
            version: Some(7),
            target_duration: u64::from(self.segment_seconds),
            media_sequence: 0,
            segments,
            playlist_type: Some(MediaPlaylistType::Vod),
            independent_segments: true,
            end_list: true,
            ..MediaPlaylist::default()
        };
        let mut out = Vec::new();
        // Writing to a Vec cannot fail; an error would leave a truncated playlist, which the
        // missing ENDLIST makes visible to the player.
        let _ = playlist.write_to(&mut out);
        String::from_utf8_lossy(&out).into_owned()
    }
}
