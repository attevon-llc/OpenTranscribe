//! The frames between the parent and the decoder child.
//!
//! One socketpair, both directions, length-prefixed (`u32` big-endian, via
//! `tokio_util::codec::LengthDelimitedCodec`, which enforces the frame cap before it allocates).
//! A body is a one-byte tag followed by fixed big-endian fields, and the two parsers are total:
//! any byte string gives `Ok` or `Err`, never a panic and never an allocation above the cap.
//!
//! The parent treats the child as hostile once it has parsed media, so everything the child sends
//! is validated here and by the session (offsets, lengths, indices, totals).

use bytes::{BufMut, Bytes, BytesMut};
use ot_engine_core::AudioSeconds;
use tokio_util::codec::LengthDelimitedCodec;

use crate::decoder::{CodecKind, ContainerKind, MAX_BLOCK_SAMPLES, StreamProbe};

/// Most decoders a probe may list.
const MAX_OPENED_DECODERS: usize = 8;

/// Why a frame was refused.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum ProtocolError {
    /// The frame ended before a field did.
    #[error("frame is truncated")]
    Truncated,
    /// The tag is not one the direction allows.
    #[error("unknown frame tag {0}")]
    UnknownTag(u8),
    /// A field has a value the protocol does not define.
    #[error("invalid value in frame")]
    Invalid,
    /// A PCM block is larger than one second.
    #[error("PCM block larger than {MAX_BLOCK_SAMPLES} samples")]
    OversizeBlock,
    /// Bytes remain after the last field.
    #[error("trailing bytes after frame")]
    Trailing,
}

/// What the child may report as a failure of the media.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ChildFailure {
    /// No audio stream.
    NoAudioStream,
    /// The requested track does not exist.
    TrackOutOfRange,
    /// Damaged or not media.
    Corrupt,
    /// No demuxer or decoder.
    Unsupported,
    /// Encrypted.
    Drm,
    /// Out of address space.
    OutOfMemory,
    /// Anything else.
    Internal,
}

impl ChildFailure {
    const fn code(self) -> u8 {
        self as u8
    }

    const fn from_code(code: u8) -> Option<Self> {
        Some(match code {
            0 => Self::NoAudioStream,
            1 => Self::TrackOutOfRange,
            2 => Self::Corrupt,
            3 => Self::Unsupported,
            4 => Self::Drm,
            5 => Self::OutOfMemory,
            6 => Self::Internal,
            _ => return None,
        })
    }
}

/// The parent's opening frame: everything the child needs and may not ask for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Start {
    /// Audio stream to decode.
    pub audio_stream_index: u32,
    /// Size of the object, so the child's seek-to-end works.
    pub object_size: u64,
    /// Samples after which the child stops.
    pub max_samples: u64,
    /// `RLIMIT_CPU` the child sets on itself.
    pub cpu_seconds: u32,
    /// `RLIMIT_AS` the child sets on itself.
    pub address_space_mib: u32,
    /// Largest `Read` the parent will serve (`decode.read_chunk_mib`).
    pub max_read: u32,
}

/// Frames the parent sends.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ParentFrame {
    /// The opening frame.
    Start(Start),
    /// The answer to a `Read`; at most the requested length, shorter only at the end.
    Data(Bytes),
    /// The parent could not read the range.
    ReadFailed,
}

/// Frames the child sends.
#[derive(Debug, Clone, PartialEq)]
pub enum ChildFrame {
    /// A request for `len` bytes at `offset`.
    Read {
        /// Byte offset.
        offset: u64,
        /// Bytes wanted.
        len: u32,
    },
    /// The stream is open.
    Probe(StreamProbe),
    /// A block of decoded audio.
    Pcm {
        /// Position in the stream.
        index: u64,
        /// At most one second of s16 samples.
        samples: Box<[i16]>,
    },
    /// The stream ended; the total lets the parent check it saw every block.
    Done {
        /// Samples sent.
        total_samples: u64,
    },
    /// The media cannot be decoded.
    Failed(ChildFailure),
}

const T_START: u8 = 0x01;
const T_DATA: u8 = 0x02;
const T_READ_FAILED: u8 = 0x03;
const T_READ: u8 = 0x10;
const T_PROBE: u8 = 0x11;
const T_PCM: u8 = 0x12;
const T_DONE: u8 = 0x13;
const T_FAILED: u8 = 0x14;

/// The codec both sides frame with: `max_data` is the largest `Data` or `Pcm` payload.
pub fn codec(max_data: usize) -> LengthDelimitedCodec {
    let pcm_bytes = MAX_BLOCK_SAMPLES * 2;
    LengthDelimitedCodec::builder()
        .max_frame_length(max_data.max(pcm_bytes) + 64)
        .new_codec()
}

/// A checked cursor: every read says `Truncated` instead of panicking.
struct Cursor<'a>(&'a [u8]);

impl<'a> Cursor<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8], ProtocolError> {
        if self.0.len() < n {
            return Err(ProtocolError::Truncated);
        }
        let (head, tail) = self.0.split_at(n);
        self.0 = tail;
        Ok(head)
    }

    fn array<const N: usize>(&mut self) -> Result<[u8; N], ProtocolError> {
        self.take(N)?
            .try_into()
            .map_err(|_| ProtocolError::Truncated)
    }

    fn u8(&mut self) -> Result<u8, ProtocolError> {
        Ok(self.array::<1>()?[0])
    }

    fn u32(&mut self) -> Result<u32, ProtocolError> {
        Ok(u32::from_be_bytes(self.array()?))
    }

    fn u64(&mut self) -> Result<u64, ProtocolError> {
        Ok(u64::from_be_bytes(self.array()?))
    }

    fn i64(&mut self) -> Result<i64, ProtocolError> {
        Ok(i64::from_be_bytes(self.array()?))
    }

    fn rest(&mut self) -> &'a [u8] {
        std::mem::take(&mut self.0)
    }

    fn finish(&self) -> Result<(), ProtocolError> {
        if self.0.is_empty() {
            Ok(())
        } else {
            Err(ProtocolError::Trailing)
        }
    }
}

impl ParentFrame {
    /// Serialises the frame body.
    pub fn encode(&self) -> Bytes {
        let mut out = BytesMut::new();
        match self {
            Self::Start(s) => {
                out.put_u8(T_START);
                out.put_u32(s.audio_stream_index);
                out.put_u64(s.object_size);
                out.put_u64(s.max_samples);
                out.put_u32(s.cpu_seconds);
                out.put_u32(s.address_space_mib);
                out.put_u32(s.max_read);
            }
            Self::Data(data) => {
                out.put_u8(T_DATA);
                out.put_slice(data);
            }
            Self::ReadFailed => out.put_u8(T_READ_FAILED),
        }
        out.freeze()
    }

    /// Parses a frame body (the child's side).
    ///
    /// # Errors
    /// [`ProtocolError`] for anything that is not a well-formed parent frame.
    pub fn decode(body: &[u8]) -> Result<Self, ProtocolError> {
        let mut c = Cursor(body);
        let frame = match c.u8()? {
            T_START => Self::Start(Start {
                audio_stream_index: c.u32()?,
                object_size: c.u64()?,
                max_samples: c.u64()?,
                cpu_seconds: c.u32()?,
                address_space_mib: c.u32()?,
                max_read: c.u32()?,
            }),
            T_DATA => return Ok(Self::Data(Bytes::copy_from_slice(c.rest()))),
            T_READ_FAILED => Self::ReadFailed,
            other => return Err(ProtocolError::UnknownTag(other)),
        };
        c.finish()?;
        Ok(frame)
    }
}

impl ChildFrame {
    /// Serialises the frame body.
    pub fn encode(&self) -> Bytes {
        let mut out = BytesMut::new();
        match self {
            Self::Read { offset, len } => {
                out.put_u8(T_READ);
                out.put_u64(*offset);
                out.put_u32(*len);
            }
            Self::Probe(p) => {
                out.put_u8(T_PROBE);
                out.put_u8(p.container.code());
                out.put_u32(p.audio_streams);
                out.put_u32(p.selected);
                out.put_i64(p.duration.map_or(-1, micros));
                out.put_u8(
                    u8::try_from(p.opened_decoders.len().min(MAX_OPENED_DECODERS)).unwrap_or(0),
                );
                for codec in p.opened_decoders.iter().take(MAX_OPENED_DECODERS) {
                    out.put_u8(codec.code());
                }
            }
            Self::Pcm { index, samples } => {
                out.put_u8(T_PCM);
                out.put_u64(*index);
                for s in samples.iter() {
                    out.put_i16_le(*s);
                }
            }
            Self::Done { total_samples } => {
                out.put_u8(T_DONE);
                out.put_u64(*total_samples);
            }
            Self::Failed(kind) => {
                out.put_u8(T_FAILED);
                out.put_u8(kind.code());
            }
        }
        out.freeze()
    }

    /// Parses a frame body (the parent's side).
    ///
    /// # Errors
    /// [`ProtocolError`] for anything that is not a well-formed child frame.
    pub fn decode(body: &[u8]) -> Result<Self, ProtocolError> {
        let mut c = Cursor(body);
        let frame = match c.u8()? {
            T_READ => Self::Read {
                offset: c.u64()?,
                len: c.u32()?,
            },
            T_PROBE => Self::Probe(decode_probe(&mut c)?),
            T_PCM => {
                let index = c.u64()?;
                let raw = c.rest();
                if raw.len() % 2 != 0 {
                    return Err(ProtocolError::Invalid);
                }
                if raw.len() / 2 > MAX_BLOCK_SAMPLES {
                    return Err(ProtocolError::OversizeBlock);
                }
                let samples = raw
                    .chunks_exact(2)
                    .map(|b| i16::from_le_bytes([b[0], b[1]]))
                    .collect();
                return Ok(Self::Pcm { index, samples });
            }
            T_DONE => Self::Done {
                total_samples: c.u64()?,
            },
            T_FAILED => {
                Self::Failed(ChildFailure::from_code(c.u8()?).ok_or(ProtocolError::Invalid)?)
            }
            other => return Err(ProtocolError::UnknownTag(other)),
        };
        c.finish()?;
        Ok(frame)
    }
}

fn decode_probe(c: &mut Cursor<'_>) -> Result<StreamProbe, ProtocolError> {
    let container = ContainerKind::from_code(c.u8()?).ok_or(ProtocolError::Invalid)?;
    let audio_streams = c.u32()?;
    let selected = c.u32()?;
    let duration = match c.i64()? {
        -1 => None,
        us if us >= 0 => Some(seconds(us)),
        _ => return Err(ProtocolError::Invalid),
    };
    let count = usize::from(c.u8()?);
    if count > MAX_OPENED_DECODERS {
        return Err(ProtocolError::Invalid);
    }
    let opened_decoders = (0..count)
        .map(|_| CodecKind::from_code(c.u8()?).ok_or(ProtocolError::Invalid))
        .collect::<Result<Vec<_>, _>>()?;
    Ok(StreamProbe {
        container,
        audio_streams,
        selected,
        duration,
        opened_decoders,
    })
}

#[expect(
    clippy::cast_possible_truncation,
    reason = "durations stay far below 2^63 microseconds"
)]
fn micros(d: AudioSeconds) -> i64 {
    (d.0.max(0.0) * 1e6) as i64
}

#[expect(
    clippy::cast_precision_loss,
    reason = "microsecond counts stay far below 2^52"
)]
fn seconds(us: i64) -> AudioSeconds {
    AudioSeconds(us as f64 / 1e6)
}

#[cfg(test)]
mod tests {
    use proptest::prelude::*;

    use super::*;

    fn probe() -> StreamProbe {
        StreamProbe {
            container: ContainerKind::Mp4,
            audio_streams: 2,
            selected: 1,
            duration: Some(AudioSeconds(12.5)),
            opened_decoders: vec![CodecKind::Aac],
        }
    }

    #[test]
    fn frames_round_trip() {
        let start = Start {
            audio_stream_index: 1,
            object_size: 1 << 40,
            max_samples: 9,
            cpu_seconds: 30,
            address_space_mib: 1024,
            max_read: 4 << 20,
        };
        for frame in [
            ParentFrame::Start(start),
            ParentFrame::Data(Bytes::from_static(b"xyz")),
            ParentFrame::ReadFailed,
        ] {
            assert_eq!(ParentFrame::decode(&frame.encode()), Ok(frame));
        }
        let frames = [
            ChildFrame::Read {
                offset: 7,
                len: 4096,
            },
            ChildFrame::Probe(probe()),
            ChildFrame::Pcm {
                index: 3,
                samples: vec![-1, 0, 32767].into(),
            },
            ChildFrame::Done { total_samples: 99 },
            ChildFrame::Failed(ChildFailure::Drm),
        ];
        for frame in frames {
            assert_eq!(ChildFrame::decode(&frame.encode()), Ok(frame));
        }
        let mut no_duration = probe();
        no_duration.duration = None;
        let encoded = ChildFrame::Probe(no_duration.clone()).encode();
        assert_eq!(
            ChildFrame::decode(&encoded),
            Ok(ChildFrame::Probe(no_duration))
        );
    }

    #[test]
    fn oversize_and_malformed_frames_are_refused() {
        let big = ChildFrame::Pcm {
            index: 0,
            samples: vec![0; MAX_BLOCK_SAMPLES + 1].into(),
        }
        .encode();
        assert_eq!(ChildFrame::decode(&big), Err(ProtocolError::OversizeBlock));
        assert_eq!(ChildFrame::decode(&[]), Err(ProtocolError::Truncated));
        assert_eq!(
            ChildFrame::decode(&[T_READ, 0, 0]),
            Err(ProtocolError::Truncated)
        );
        assert_eq!(
            ChildFrame::decode(&[0xee]),
            Err(ProtocolError::UnknownTag(0xee))
        );
        let mut odd = ChildFrame::Pcm {
            index: 0,
            samples: vec![1].into(),
        }
        .encode()
        .to_vec();
        odd.push(0);
        assert_eq!(ChildFrame::decode(&odd), Err(ProtocolError::Invalid));
        let mut trailing = ChildFrame::Done { total_samples: 1 }.encode().to_vec();
        trailing.push(0);
        assert_eq!(ChildFrame::decode(&trailing), Err(ProtocolError::Trailing));
        // a probe claiming more decoders than allowed
        let mut p = ChildFrame::Probe(probe()).encode().to_vec();
        let count_at = 1 + 1 + 4 + 4 + 8;
        p[count_at] = 200;
        assert_eq!(ChildFrame::decode(&p), Err(ProtocolError::Invalid));
    }

    proptest! {
        #[test]
        fn protocol_rejects_oversize_and_out_of_range_frames(bytes in proptest::collection::vec(any::<u8>(), 0..2048)) {
            // Total: Ok or Err for any input, never a panic; a Pcm frame never exceeds a block.
            if let Ok(ChildFrame::Pcm { samples, .. }) = ChildFrame::decode(&bytes) {
                prop_assert!(samples.len() <= MAX_BLOCK_SAMPLES);
            }
            let _ = ParentFrame::decode(&bytes);
        }

        #[test]
        fn a_valid_frame_with_a_mutated_byte_still_parses_or_errs(
            index in any::<u64>(),
            samples in proptest::collection::vec(any::<i16>(), 0..64),
            flip in any::<(usize, u8)>(),
        ) {
            let mut body = ChildFrame::Pcm { index, samples: samples.into() }.encode().to_vec();
            let at = flip.0 % body.len();
            body[at] ^= flip.1;
            let _ = ChildFrame::decode(&body);
        }
    }
}
