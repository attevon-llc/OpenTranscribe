//! Cuts the child's fragmented-MP4 stream into the init segment and HLS media segments (plan
//! section 3.4).
//!
//! Top-level boxes are read one at a time ([`mp4_atom::Header`] first, so a box is never held
//! beyond `max_box_bytes`). Everything before the first `moof` is the init segment and must hold
//! `ftyp` and `moov`. Each `moof` starts at `tfdt.baseMediaDecodeTime / mdhd.timescale` of the
//! primary track (the first `trak`: the video when there is one), less the timeline origin
//! (`ot_engine_audio::ffmpeg::args::PLAYBACK_TIMELINE_ORIGIN_S`); it and the boxes after it (its `mdat`) go to segment
//! `floor(t / seg + ε)`. A segment is complete when a fragment of a later
//! segment arrives, or at the end of the stream.
//!
//! Docs: <https://docs.rs/mp4-atom/0.17.1/mp4_atom/> (`Header`, `DecodeMaybe`, `Moov`, `Moof`),
//! ISO/IEC 14496-12 sections 8.8.4 (`moof`) and 8.8.12 (`tfdt`).

use mp4_atom::{Buf as _, DecodeMaybe as _, FourCC, Header, Moof, Moov, Stsd};

use crate::playlist::SegmentPlan;
use ot_engine_audio::ffmpeg::args::PLAYBACK_TIMELINE_ORIGIN_S;

/// Why the stream could not be cut.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum SplitError {
    /// A box is larger than `max_box_bytes`, or declares no size (to the end of the stream).
    #[error("a {kind} box of {size:?} bytes is over the box limit")]
    BoxTooLarge {
        /// The box type.
        kind: String,
        /// Its declared size; `None`: to the end of the stream.
        size: Option<u64>,
    },
    /// A segment grew past `max_segment_bytes`.
    #[error("segment {0} is over the segment size limit")]
    SegmentTooLarge(u32),
    /// The stream is not the fragmented MP4 the job asked for.
    #[error("not a fragmented MP4 stream: {0}")]
    Protocol(String),
}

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
    pending: Vec<u8>,
    init: Vec<u8>,
    primary: Option<(u32, u32)>,
    current: Option<(u32, Vec<u8>)>,
}

const MOOF: FourCC = FourCC::new(b"moof");
const MOOV: FourCC = FourCC::new(b"moov");
const FTYP: FourCC = FourCC::new(b"ftyp");

impl Splitter {
    /// A splitter for a job that starts at segment `start_segment`: no fragment of it is filed
    /// before that segment.
    #[must_use]
    pub fn new(plan: SegmentPlan, limits: SplitLimits, start_segment: u32) -> Self {
        Self {
            plan,
            limits,
            start_segment,
            pending: Vec::new(),
            init: Vec::new(),
            primary: None,
            current: None,
        }
    }

    /// The segment the next fragment goes to, once one has been seen.
    #[must_use]
    pub fn current_segment(&self) -> Option<u32> {
        self.current.as_ref().map(|(n, _)| *n)
    }

    /// Feeds `data`; returns the pieces it completed, in order.
    ///
    /// # Errors
    /// [`SplitError`]; the job ends.
    pub fn push(&mut self, data: &[u8]) -> Result<Vec<Piece>, SplitError> {
        self.pending.extend_from_slice(data);
        let mut pieces = Vec::new();
        while let Some((kind, len)) = self.next_box()? {
            let body: Vec<u8> = self.pending.drain(..len).collect();
            self.take_box(kind, body, &mut pieces)?;
        }
        Ok(pieces)
    }

    /// Ends the stream: the last segment is complete.
    ///
    /// # Errors
    /// [`SplitError::Protocol`] when bytes of an incomplete box are left over.
    pub fn finish(mut self) -> Result<Option<Piece>, SplitError> {
        if !self.pending.is_empty() {
            return Err(SplitError::Protocol(format!(
                "{} bytes of a truncated box at the end",
                self.pending.len()
            )));
        }
        Ok(self
            .current
            .take()
            .map(|(n, bytes)| Piece::Segment { n, bytes }))
    }

    /// The type and full length of the next box, when all of it is buffered.
    fn next_box(&self) -> Result<Option<(FourCC, usize)>, SplitError> {
        let mut view: &[u8] = &self.pending;
        let before = view.remaining();
        let header = Header::decode_maybe(&mut view)
            .map_err(|e| SplitError::Protocol(format!("box header: {e}")))?;
        let Some(header) = header else {
            return Ok(None);
        };
        let header_len = before - view.remaining();
        let too_large = || SplitError::BoxTooLarge {
            kind: header.kind.to_string(),
            size: header.size.map(|s| s as u64),
        };
        let Some(size) = header.size else {
            return Err(too_large());
        };
        let total = size.checked_add(header_len).ok_or_else(too_large)?;
        if total as u64 > self.limits.max_box_bytes {
            return Err(too_large());
        }
        Ok((self.pending.len() >= total).then_some((header.kind, total)))
    }

    fn take_box(
        &mut self,
        kind: FourCC,
        bytes: Vec<u8>,
        pieces: &mut Vec<Piece>,
    ) -> Result<(), SplitError> {
        if kind == MOOF {
            if self.primary.is_none() {
                pieces.push(Piece::Init(self.finish_init()?));
            }
            let n = self.bin_of_moof(&bytes)?;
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
        } else if self.primary.is_none() {
            if self.init.len() as u64 + bytes.len() as u64 > self.limits.max_box_bytes {
                return Err(SplitError::Protocol(
                    "init segment over the box limit".into(),
                ));
            }
            self.init.extend_from_slice(&bytes);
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

    fn finish_init(&mut self) -> Result<Init, SplitError> {
        let init = std::mem::take(&mut self.init);
        let (ftyp, moov) = split_init(&init)?;
        if !ftyp {
            return Err(SplitError::Protocol("no ftyp before the first moof".into()));
        }
        let moov =
            moov.ok_or_else(|| SplitError::Protocol("no moov before the first moof".into()))?;
        let first = moov
            .trak
            .first()
            .ok_or_else(|| SplitError::Protocol("moov has no track".into()))?;
        let timescale = first.mdia.mdhd.timescale;
        if timescale == 0 {
            return Err(SplitError::Protocol("timescale 0".into()));
        }
        self.primary = Some((first.tkhd.track_id, timescale));
        Ok(Init {
            sample_descriptions: moov
                .trak
                .iter()
                .map(|t| t.mdia.minf.stbl.stsd.clone())
                .collect(),
            bytes: init,
        })
    }

    fn bin_of_moof(&self, bytes: &[u8]) -> Result<u32, SplitError> {
        let moof = Moof::decode_maybe(&mut &bytes[..])
            .map_err(|e| SplitError::Protocol(format!("moof: {e}")))?
            .ok_or_else(|| SplitError::Protocol("short moof".into()))?;
        let (track, timescale) = self.primary.unwrap_or_default();
        let traf = moof
            .traf
            .iter()
            .find(|t| t.tfhd.track_id == track)
            .ok_or_else(|| SplitError::Protocol(format!("moof without track {track}")))?;
        let tfdt = traf
            .tfdt
            .as_ref()
            .ok_or_else(|| SplitError::Protocol("traf without tfdt".into()))?;
        #[expect(
            clippy::cast_precision_loss,
            reason = "a decode time in ticks: f64 is exact below 2^53 ticks, centuries of media"
        )]
        let t = tfdt.base_media_decode_time as f64 / f64::from(timescale);
        #[expect(clippy::cast_precision_loss, reason = "a constant of one second")]
        let position = t - PLAYBACK_TIMELINE_ORIGIN_S as f64;
        Ok(self.plan.bin_of(position).max(self.start_segment))
    }
}

/// Whether the init holds an `ftyp`, and its decoded `moov`.
fn split_init(init: &[u8]) -> Result<(bool, Option<Moov>), SplitError> {
    let mut view: &[u8] = init;
    let (mut ftyp, mut moov) = (false, None);
    while view.has_remaining() {
        let mut peek = view;
        let header = Header::decode_maybe(&mut peek)
            .map_err(|e| SplitError::Protocol(format!("init: {e}")))?
            .ok_or_else(|| SplitError::Protocol("init: short header".into()))?;
        let len = (view.remaining() - peek.remaining()) + header.size.unwrap_or(peek.remaining());
        let (this, rest) = view.split_at(len.min(view.len()));
        if header.kind == FTYP {
            ftyp = true;
        } else if header.kind == MOOV {
            moov = Moov::decode_maybe(&mut &this[..])
                .map_err(|e| SplitError::Protocol(format!("moov: {e}")))?;
        }
        view = rest;
    }
    Ok((ftyp, moov))
}
