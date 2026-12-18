//! Top-level boxes of a fragmented-MP4 stream, read one at a time, and what the splitter and the
//! keyframe scan read from them.
//!
//! `BoxStream` buffers pushed bytes and hands out whole boxes, header first
//! ([`mp4_atom::Header`]), so a box is never held beyond `max_box_bytes`. `parse_init` reads the
//! `moov` of an init segment, and `fragment_start_s` the `tfdt` of the primary track of a
//! `moof`.
//!
//! Docs: <https://docs.rs/mp4-atom/0.17.1/mp4_atom/> (`Header`, `DecodeMaybe`, `Moov`, `Moof`),
//! ISO/IEC 14496-12 sections 8.8.4 (`moof`) and 8.8.12 (`tfdt`).

use mp4_atom::{Buf as _, DecodeMaybe as _, Encode as _, FourCC, Header, Moof, Moov, Stsd};

/// Why the stream could not be read.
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

/// `moof`.
pub(crate) const MOOF: FourCC = FourCC::new(b"moof");
const MOOV: FourCC = FourCC::new(b"moov");
const FTYP: FourCC = FourCC::new(b"ftyp");

/// A push parser that returns whole top-level boxes.
#[derive(Debug)]
pub(crate) struct BoxStream {
    pending: Vec<u8>,
    max_box_bytes: u64,
}

impl BoxStream {
    /// A reader that refuses a box larger than `max_box_bytes`.
    #[must_use]
    pub(crate) fn new(max_box_bytes: u64) -> Self {
        Self {
            pending: Vec::new(),
            max_box_bytes,
        }
    }

    /// Buffers `data`.
    pub(crate) fn push(&mut self, data: &[u8]) {
        self.pending.extend_from_slice(data);
    }

    /// Bytes buffered of a box that is not complete.
    #[must_use]
    pub(crate) fn leftover(&self) -> usize {
        self.pending.len()
    }

    /// The next whole box (its type and every byte, header included), if one is buffered.
    ///
    /// # Errors
    /// [`SplitError`] for a header that does not parse or a box over the limit.
    pub(crate) fn next_box(&mut self) -> Result<Option<(FourCC, Vec<u8>)>, SplitError> {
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
        if total as u64 > self.max_box_bytes {
            return Err(too_large());
        }
        if self.pending.len() < total {
            return Ok(None);
        }
        Ok(Some((header.kind, self.pending.drain(..total).collect())))
    }
}

/// What an init segment says about the stream.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct InitInfo {
    /// The first track's id and timescale: fragments are placed by it.
    pub primary: (u32, u32),
    /// Every track's id and timescale.
    pub timescales: Vec<(u32, u32)>,
    /// The sample descriptions of every track, in order.
    pub sample_descriptions: Vec<Stsd>,
}

/// Reads an init segment (`ftyp` + `moov`).
///
/// # Errors
/// [`SplitError::Protocol`] when `ftyp` or `moov` is missing or `moov` has no track.
pub(crate) fn parse_init(init: &[u8]) -> Result<InitInfo, SplitError> {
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
    if !ftyp {
        return Err(SplitError::Protocol("no ftyp before the first moof".into()));
    }
    let moov = moov.ok_or_else(|| SplitError::Protocol("no moov before the first moof".into()))?;
    let first = moov
        .trak
        .first()
        .ok_or_else(|| SplitError::Protocol("moov has no track".into()))?;
    let timescale = first.mdia.mdhd.timescale;
    if timescale == 0 {
        return Err(SplitError::Protocol("timescale 0".into()));
    }
    Ok(InitInfo {
        primary: (first.tkhd.track_id, timescale),
        timescales: moov
            .trak
            .iter()
            .map(|t| (t.tkhd.track_id, t.mdia.mdhd.timescale))
            .collect(),
        sample_descriptions: moov
            .trak
            .iter()
            .map(|t| t.mdia.minf.stbl.stsd.clone())
            .collect(),
    })
}

/// Where the fragment `moof` starts, seconds: `tfdt.baseMediaDecodeTime / timescale` of the
/// `primary` track (its id and timescale).
///
/// # Errors
/// [`SplitError::Protocol`] for a `moof` that does not parse or has no `tfdt` for the track.
pub(crate) fn fragment_start_s(moof: &[u8], primary: (u32, u32)) -> Result<f64, SplitError> {
    let moof = Moof::decode_maybe(&mut &moof[..])
        .map_err(|e| SplitError::Protocol(format!("moof: {e}")))?
        .ok_or_else(|| SplitError::Protocol("short moof".into()))?;
    let (track, timescale) = primary;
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
    Ok(t)
}

/// `moof` with every track's `tfdt` moved by `shift_s` seconds (negative: earlier; a track
/// cannot go before 0). The box keeps its size, so the `trun` data offsets stay right.
///
/// # Errors
/// [`SplitError::Protocol`] for a `moof` that does not parse, has a track the init does not know,
/// or does not encode back to the same length.
pub(crate) fn shift_fragment(
    moof: &[u8],
    shift_s: f64,
    timescales: &[(u32, u32)],
) -> Result<Vec<u8>, SplitError> {
    let mut parsed = Moof::decode_maybe(&mut &moof[..])
        .map_err(|e| SplitError::Protocol(format!("moof: {e}")))?
        .ok_or_else(|| SplitError::Protocol("short moof".into()))?;
    for traf in &mut parsed.traf {
        let (_, timescale) = timescales
            .iter()
            .find(|(id, _)| *id == traf.tfhd.track_id)
            .ok_or_else(|| {
                SplitError::Protocol(format!("moof of unknown track {}", traf.tfhd.track_id))
            })?;
        let tfdt = traf
            .tfdt
            .as_mut()
            .ok_or_else(|| SplitError::Protocol("traf without tfdt".into()))?;
        #[expect(
            clippy::cast_precision_loss,
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "ticks of a decode time: exact in f64 below 2^53, rounded back and clamped at 0"
        )]
        {
            let moved = tfdt.base_media_decode_time as f64 + shift_s * f64::from(*timescale);
            tfdt.base_media_decode_time = moved.round().max(0.0) as u64;
        }
    }
    let mut out = Vec::with_capacity(moof.len());
    parsed
        .encode(&mut out)
        .map_err(|e| SplitError::Protocol(format!("moof encode: {e}")))?;
    if out.len() != moof.len() {
        return Err(SplitError::Protocol(
            "a moof does not encode back to its own length".into(),
        ));
    }
    Ok(out)
}
