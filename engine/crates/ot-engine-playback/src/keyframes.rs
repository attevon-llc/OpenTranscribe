//! The keyframe scan of a copy rendition (plan route 2, `hls_copy`).
//!
//! A copied video stream can only be cut where the source has a keyframe, so the segment
//! boundaries of the VOD playlist come from the source's own GOP structure instead of from
//! `n·seg`. The scan is the copy job itself without audio and run to the end: ffmpeg remuxes the
//! video packets into fragmented MP4 with one fragment per keyframe (`frag_keyframe`), and each
//! fragment's `tfdt` is that keyframe's time on the very timeline the copy jobs write. The scan
//! reads demuxed packets only, so it costs about the read of the file, no decode. The boundaries
//! therefore agree with what a job's [`crate::splitter::Splitter`] sees, which a separate
//! `ffprobe -show_packets` pass would only approximate (it prints presentation times, the muxer
//! writes shifted decode times), and the sandboxed child stays the one binary the runner starts.
//!
//! The times are absolute (`-copyts`): the first boundary is the first keyframe's own time, which
//! is not 0 for a transport stream or a Matroska file whose video starts late, and
//! [`crate::playlist::SegmentPlan::from_keyframes`] makes the rest relative to it. A segment starts
//! at the first keyframe at least `target_s` after the previous boundary.
//!
//! Docs: <https://ffmpeg.org/ffmpeg-formats.html#mov_002c-mp4_002c-ismv> (`frag_keyframe`),
//! RFC 8216 section 4.3.2.1 (every segment must start on a keyframe when the playlist says
//! `EXT-X-INDEPENDENT-SEGMENTS`).

use mp4_atom::FourCC;

use crate::boxes::{BoxStream, MOOF, SplitError, fragment_start_s, parse_init};

/// Keyframes closer than this to the target length still count as reaching it (timescale
/// rounding of a 6 s GOP must not push the boundary to the next keyframe).
const REACH_TOLERANCE_S: f64 = 1e-3;

/// Most segments a scan may produce; a longer file has a bad `target_s` or a bad duration.
pub(crate) const MAX_SEGMENTS: usize = 200_000;

/// Reads the scan's stdout and keeps the segment boundaries.
#[derive(Debug)]
pub struct KeyframeScan {
    boxes: BoxStream,
    init: Vec<u8>,
    primary: Option<(u32, u32)>,
    target_s: f64,
    boundaries: Vec<f64>,
}

impl KeyframeScan {
    /// A scan for segments of at least `target_s` seconds, refusing boxes over `max_box_bytes`.
    #[must_use]
    pub fn new(target_s: f64, max_box_bytes: u64) -> Self {
        Self {
            boxes: BoxStream::new(max_box_bytes),
            init: Vec::new(),
            primary: None,
            target_s,
            boundaries: Vec::new(),
        }
    }

    /// Feeds `data`.
    ///
    /// # Errors
    /// [`SplitError`] for a stream that is not fragmented MP4, a box over the limit, or more
    /// than `MAX_SEGMENTS` boundaries.
    pub fn push(&mut self, data: &[u8]) -> Result<(), SplitError> {
        self.boxes.push(data);
        while let Some((kind, bytes)) = self.boxes.next_box()? {
            self.take(kind, &bytes)?;
        }
        Ok(())
    }

    fn take(&mut self, kind: FourCC, bytes: &[u8]) -> Result<(), SplitError> {
        if kind != MOOF {
            if self.primary.is_none() {
                self.init.extend_from_slice(bytes);
            }
            return Ok(());
        }
        let primary = match self.primary {
            Some(p) => p,
            None => {
                let p = parse_init(&self.init)?.primary;
                self.primary = Some(p);
                p
            }
        };
        let t = fragment_start_s(bytes, primary)?;
        let Some(last) = self.boundaries.last().copied() else {
            self.boundaries.push(t);
            return Ok(());
        };
        if t > last && t - last >= self.target_s - REACH_TOLERANCE_S {
            if self.boundaries.len() >= MAX_SEGMENTS {
                return Err(SplitError::Protocol("too many segments".into()));
            }
            self.boundaries.push(t);
        }
        Ok(())
    }

    /// Ends the stream: the absolute time of each boundary, the first being the first keyframe.
    ///
    /// # Errors
    /// [`SplitError::Protocol`] for a truncated box or a stream with no fragment.
    pub fn finish(self) -> Result<Vec<f64>, SplitError> {
        if self.boxes.leftover() > 0 {
            return Err(SplitError::Protocol(format!(
                "{} bytes of a truncated box at the end",
                self.boxes.leftover()
            )));
        }
        if self.primary.is_none() {
            return Err(SplitError::Protocol("the scan produced no fragment".into()));
        }
        Ok(self.boundaries)
    }
}
