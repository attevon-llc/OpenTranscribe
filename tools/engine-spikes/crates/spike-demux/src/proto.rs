//! The socketpair protocol between the `ot-demux` child and the parent that owns the network.
//!
//! The child has no network. It sends fixed 13-byte requests; the parent answers each with an
//! `i64` status (the byte count, or a negative value on failure) followed by that many bytes.
//! Little-endian throughout.

use std::io::{self, Read, Write};

/// Request opcode: read bytes.
pub const OP_READ: u8 = 1;
/// Request opcode: object size.
pub const OP_SIZE: u8 = 2;
/// Status returned when the parent could not serve the request.
pub const STATUS_ERROR: i64 = -1;

/// A request from the child.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Request {
    /// Read `len` bytes at `offset`.
    Read {
        /// Byte offset.
        offset: u64,
        /// Maximum bytes wanted.
        len: u32,
    },
    /// Ask for the object size.
    Size,
}

impl Request {
    /// Writes the 13-byte frame.
    ///
    /// # Errors
    /// I/O failure.
    pub fn write_to(&self, out: &mut impl Write) -> io::Result<()> {
        let mut frame = [0u8; 13];
        match *self {
            Self::Read { offset, len } => {
                frame[0] = OP_READ;
                frame[1..9].copy_from_slice(&offset.to_le_bytes());
                frame[9..13].copy_from_slice(&len.to_le_bytes());
            }
            Self::Size => frame[0] = OP_SIZE,
        }
        out.write_all(&frame)
    }

    /// Reads one frame; `Ok(None)` on a clean end of stream.
    ///
    /// # Errors
    /// I/O failure, a truncated frame or an unknown opcode.
    pub fn read_from(input: &mut impl Read) -> io::Result<Option<Self>> {
        let mut frame = [0u8; 13];
        let mut filled = 0;
        while filled < frame.len() {
            match input.read(&mut frame[filled..])? {
                0 if filled == 0 => return Ok(None),
                0 => return Err(io::ErrorKind::UnexpectedEof.into()),
                n => filled += n,
            }
        }
        let offset = u64::from_le_bytes(frame[1..9].try_into().map_err(io::Error::other)?);
        let len = u32::from_le_bytes(frame[9..13].try_into().map_err(io::Error::other)?);
        match frame[0] {
            OP_READ => Ok(Some(Self::Read { offset, len })),
            OP_SIZE => Ok(Some(Self::Size)),
            other => Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!("opcode {other}"),
            )),
        }
    }
}

/// Writes a reply: status then payload.
///
/// # Errors
/// I/O failure.
pub fn write_reply(out: &mut impl Write, status: i64, payload: &[u8]) -> io::Result<()> {
    out.write_all(&status.to_le_bytes())?;
    out.write_all(payload)
}

/// Reads a reply: the status, and for a non-negative `Read` status that many bytes.
///
/// # Errors
/// I/O failure or a truncated payload.
pub fn read_reply(input: &mut impl Read, expect_payload: bool) -> io::Result<(i64, Vec<u8>)> {
    let mut status = [0u8; 8];
    input.read_exact(&mut status)?;
    let status = i64::from_le_bytes(status);
    let mut payload = Vec::new();
    if expect_payload && status > 0 {
        payload = vec![0u8; usize::try_from(status).map_err(io::Error::other)?];
        input.read_exact(&mut payload)?;
    }
    Ok((status, payload))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requests_round_trip() {
        let mut wire = Vec::new();
        Request::Read {
            offset: 1 << 40,
            len: 4096,
        }
        .write_to(&mut wire)
        .unwrap();
        Request::Size.write_to(&mut wire).unwrap();
        let mut cursor = io::Cursor::new(wire);
        assert_eq!(
            Request::read_from(&mut cursor).unwrap(),
            Some(Request::Read {
                offset: 1 << 40,
                len: 4096
            })
        );
        assert_eq!(
            Request::read_from(&mut cursor).unwrap(),
            Some(Request::Size)
        );
        assert_eq!(Request::read_from(&mut cursor).unwrap(), None);
    }

    #[test]
    fn truncated_and_unknown_frames_are_errors() {
        let mut short = io::Cursor::new(vec![OP_READ, 0, 0]);
        assert!(Request::read_from(&mut short).is_err());
        let mut bad = io::Cursor::new(vec![9u8; 13]);
        assert!(Request::read_from(&mut bad).is_err());
    }

    #[test]
    fn replies_carry_status_and_payload() {
        let mut wire = Vec::new();
        write_reply(&mut wire, 3, b"abc").unwrap();
        write_reply(&mut wire, STATUS_ERROR, b"").unwrap();
        let mut cursor = io::Cursor::new(wire);
        assert_eq!(read_reply(&mut cursor, true).unwrap(), (3, b"abc".to_vec()));
        assert_eq!(
            read_reply(&mut cursor, true).unwrap(),
            (STATUS_ERROR, Vec::new())
        );
    }
}
