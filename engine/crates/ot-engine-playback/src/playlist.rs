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

/// How a rendition of one file is cut into segments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SegmentPlan {
    duration_s: f64,
    segment_seconds: u32,
    count: u32,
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
        })
    }

    /// Number of segments.
    #[must_use]
    pub fn count(&self) -> u32 {
        self.count
    }

    /// Length of one segment, seconds.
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
        f64::from(n) * f64::from(self.segment_seconds)
    }

    /// Length of segment `n`, seconds; `None` past the end.
    #[must_use]
    pub fn length_s(&self, n: u32) -> Option<f64> {
        if n >= self.count {
            return None;
        }
        Some((self.duration_s - self.start_s(n)).min(f64::from(self.segment_seconds)))
    }

    /// The segment a time falls in: `floor(t / seg + ε)`, so a fragment that starts a few
    /// microseconds before a boundary (timescale rounding) lands in the segment it opens.
    /// Clamped to the last segment.
    #[must_use]
    pub fn bin_of(&self, t_s: f64) -> u32 {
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
