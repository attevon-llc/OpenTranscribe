//! Cuts the child's fragmented-MP4 stream into the init segment and HLS media segments (plan
//! section 3.4).
//!
//! Top-level boxes are read one at a time (`crate::boxes::BoxStream`). Everything before the
//! first `moof` is the init segment and must hold `ftyp` and `moov`. Each `moof` starts at
//! `tfdt.baseMediaDecodeTime / mdhd.timescale` of the primary track (the first `trak`: the video
//! when there is one); it and the boxes after it (its `mdat`) go to the segment that time falls
//! in. A segment is complete when a fragment of a later segment arrives, or at the end of the
//! stream.
//!
//! Where that time is measured from depends on the route:
//! - an encoded rendition writes `ORIGIN + position` itself (`-output_ts_offset`,
//!   [`ot_engine_audio::ffmpeg::args::PLAYBACK_TIMELINE_ORIGIN_S`]), so the splitter only subtracts the origin;
//! - a copy rendition (`crate::playlist::SegmentPlan::is_copy`) writes the source's own times
//!   (`-copyts`). The splitter moves every fragment onto the plan's timeline, `ORIGIN + (t -
//!   shift)`, and drops the fragments before the job's first segment: the job seeks a little
//!   early because demuxers disagree on where a seek lands.
//!
//! Docs: <https://docs.rs/mp4-atom/0.17.1/mp4_atom/> (`Header`, `DecodeMaybe`, `Moov`, `Moof`),
//! ISO/IEC 14496-12 sections 8.8.4 (`moof`) and 8.8.12 (`tfdt`).

use mp4_atom::{FourCC, Stsd};

pub use crate::boxes::SplitError;
use crate::boxes::{BoxStream, InitInfo, MOOF, fragment_start_s, parse_init, shift_fragment};
use crate::playlist::SegmentPlan;
use ot_engine_audio::ffmpeg::args::PLAYBACK_TIMELINE_ORIGIN_S as TIMELINE_ORIGIN_S;

/// A fragment this far before the job's first segment is still that segment's (timescale
/// rounding of its keyframe).
const START_TOLERANCE_S: f64 = 1e-3;

/// A finished piece of the stream.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Piece {
    /// The init segment (`ftyp` + `moov`).
    Init(Init),
    /// Media segment `n`.
    Segment {
        /// Its index.
        n: u32,
        /// `moof`+`mdat` pairs, in stream order.
        bytes: Vec<u8>,
    },
}

/// The init segment and what a restarted job's init must match.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Init {
    /// `ftyp` + `moov` as written.
    pub bytes: Vec<u8>,
    /// The sample descriptions of every track, in order: a restart's must be equal, or its
    /// segments would not decode with the stored init.
    pub sample_descriptions: Vec<Stsd>,
}

/// The splitter's bounds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SplitLimits {
    /// Largest top-level box, bytes.
    pub max_box_bytes: u64,
    /// Largest segment, bytes.
    pub max_segment_bytes: u64,
}

/// A push parser over the child's stdout.
#[derive(Debug)]
pub struct Splitter {
    plan: SegmentPlan,
    limits: SplitLimits,
    start_segment: u32,
    boxes: BoxStream,
    init: Vec<u8>,
    info: Option<InitInfo>,
    /// The open fragment is before the job's first segment and is being dropped.
    skipping: bool,
    current: Option<(u32, Vec<u8>)>,
}

impl Splitter {
    /// A splitter for a job that starts at segment `start_segment`: no fragment of it is filed
    /// before that segment.
    #[must_use]
    pub fn new(plan: SegmentPlan, limits: SplitLimits, start_segment: u32) -> Self {
        Self {
            plan,
            limits,
            start_segment,
            boxes: BoxStream::new(limits.max_box_bytes),
            init: Vec::new(),
            info: None,
            skipping: false,
            current: None,
        }
    }

    /// The segment the next fragment goes to, once one has been seen.
    #[must_use]
    pub(crate) fn current_segment(&self) -> Option<u32> {
        self.current.as_ref().map(|(n, _)| *n)
    }

    /// Feeds `data`; returns the pieces it completed, in order.
    ///
    /// # Errors
    /// [`SplitError`]; the job ends.
    pub fn push(&mut self, data: &[u8]) -> Result<Vec<Piece>, SplitError> {
        self.boxes.push(data);
        let mut pieces = Vec::new();
        while let Some((kind, body)) = self.boxes.next_box()? {
            self.take_box(kind, body, &mut pieces)?;
        }
        Ok(pieces)
    }

    /// Ends the stream: the last segment is complete.
    ///
    /// # Errors
    /// [`SplitError::Protocol`] when bytes of an incomplete box are left over.
    pub fn finish(mut self) -> Result<Option<Piece>, SplitError> {
        if self.boxes.leftover() > 0 {
            return Err(SplitError::Protocol(format!(
                "{} bytes of a truncated box at the end",
                self.boxes.leftover()
            )));
        }
        Ok(self
            .current
            .take()
            .map(|(n, bytes)| Piece::Segment { n, bytes }))
    }

    fn take_box(
        &mut self,
        kind: FourCC,
        mut bytes: Vec<u8>,
        pieces: &mut Vec<Piece>,
    ) -> Result<(), SplitError> {
        if kind == MOOF {
            if self.info.is_none() {
                pieces.push(Piece::Init(self.finish_init()?));
            }
            let Some((n, moof)) = self.place_moof(bytes)? else {
                self.skipping = true;
                return Ok(());
            };
            self.skipping = false;
            bytes = moof;
            self.open_segment(n, pieces);
        } else if self.info.is_none() {
            if self.init.len() as u64 + bytes.len() as u64 > self.limits.max_box_bytes {
                return Err(SplitError::Protocol(
                    "init segment over the box limit".into(),
                ));
            }
            self.init.extend_from_slice(&bytes);
            return Ok(());
        } else if self.skipping {
            return Ok(());
        }
        let Some((n, seg)) = &mut self.current else {
            return Err(SplitError::Protocol(format!("{kind} after the init")));
        };
        seg.extend_from_slice(&bytes);
        if seg.len() as u64 > self.limits.max_segment_bytes {
            return Err(SplitError::SegmentTooLarge(*n));
        }
        Ok(())
    }

    /// Closes the open segment when fragment of segment `n` starts a later one.
    fn open_segment(&mut self, n: u32, pieces: &mut Vec<Piece>) {
        match self.current_segment() {
            Some(open) if n > open => {
                if let Some((done, seg)) = self.current.replace((n, Vec::new())) {
                    pieces.push(Piece::Segment {
                        n: done,
                        bytes: seg,
                    });
                }
            }
            None => self.current = Some((n, Vec::new())),
            // A fragment that starts before the open segment stays in it.
            Some(_) => {}
        }
    }

    fn finish_init(&mut self) -> Result<Init, SplitError> {
        let init = std::mem::take(&mut self.init);
        let info = parse_init(&init)?;
        let sample_descriptions = info.sample_descriptions.clone();
        self.info = Some(info);
        Ok(Init {
            sample_descriptions,
            bytes: init,
        })
    }

    /// The segment a `moof` belongs to and the bytes to file (retimed for a copy plan); `None`
    /// for a fragment before the job's first segment.
    fn place_moof(&self, moof: Vec<u8>) -> Result<Option<(u32, Vec<u8>)>, SplitError> {
        let Some(info) = &self.info else {
            return Err(SplitError::Protocol("a fragment before the init".into()));
        };
        let t = fragment_start_s(&moof, info.primary)?;
        let Some(shift) = self.plan.copy_shift_s() else {
            #[expect(clippy::cast_precision_loss, reason = "a constant of one second")]
            let position = t - TIMELINE_ORIGIN_S as f64;
            return Ok(Some((
                self.plan.bin_of(position).max(self.start_segment),
                moof,
            )));
        };
        let position = t - shift;
        if position < self.plan.start_s(self.start_segment) - START_TOLERANCE_S {
            return Ok(None);
        }
        #[expect(clippy::cast_precision_loss, reason = "a constant of one second")]
        let origin = TIMELINE_ORIGIN_S as f64;
        let moved = shift_fragment(&moof, origin - shift, &info.timescales)?;
        Ok(Some((self.plan.bin_of(position), moved)))
    }
}
