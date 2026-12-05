//! The child's side of the relay: a `Read + Seek` over the socketpair to the parent, which owns
//! the network. Handed to libav through ffmpeg-next's own custom I/O (`StreamIo::from_read_seek`,
//! libavformat's documented `avio_alloc_context` pattern), so no AVIO code is written here.

use std::io::{self, Read, Seek, SeekFrom, Write};

use crate::proto::{Request, read_reply};

/// Largest single read requested of the parent.
pub const MAX_REQUEST: usize = 4 << 20;

/// A remote object read through a parent over any duplex stream.
pub struct Relay<S> {
    stream: S,
    pos: u64,
    size: u64,
}

impl<S: Read + Write> Relay<S> {
    /// Asks the parent for the object size and starts at offset 0.
    ///
    /// # Errors
    /// Socket failure or a size error from the parent.
    pub fn open(mut stream: S) -> io::Result<Self> {
        Request::Size.write_to(&mut stream)?;
        let (status, _) = read_reply(&mut stream, false)?;
        let size = u64::try_from(status)
            .map_err(|_| io::Error::other("parent could not size the object"))?;
        Ok(Self {
            stream,
            pos: 0,
            size,
        })
    }

    /// Object size in bytes.
    pub fn size(&self) -> u64 {
        self.size
    }
}

impl<S: Read + Write> Read for Relay<S> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if self.pos >= self.size || buf.is_empty() {
            return Ok(0);
        }
        let len = buf.len().min(MAX_REQUEST);
        Request::Read {
            offset: self.pos,
            len: len as u32,
        }
        .write_to(&mut self.stream)?;
        let (status, payload) = read_reply(&mut self.stream, true)?;
        if status < 0 {
            return Err(io::Error::other("parent failed to fetch the range"));
        }
        let n = payload.len().min(buf.len());
        buf[..n].copy_from_slice(&payload[..n]);
        self.pos += n as u64;
        Ok(n)
    }
}

impl<S: Read + Write> Seek for Relay<S> {
    fn seek(&mut self, from: SeekFrom) -> io::Result<u64> {
        let target = match from {
            SeekFrom::Start(n) => i128::from(n),
            SeekFrom::Current(d) => i128::from(self.pos) + i128::from(d),
            SeekFrom::End(d) => i128::from(self.size) + i128::from(d),
        };
        self.pos = u64::try_from(target)
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "seek before start"))?;
        Ok(self.pos)
    }
}

#[cfg(test)]
mod tests {
    use std::os::unix::net::UnixStream;

    use super::*;
    use crate::range::ReadAhead;
    use crate::relay::serve;
    use crate::source::FileRange;

    #[test]
    fn a_child_reads_and_seeks_a_real_file_through_the_parent() {
        let dir = std::env::temp_dir().join(format!("spike-relay-io-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("o.bin");
        let data: Vec<u8> = (0..200_000u32).map(|i| (i % 253) as u8).collect();
        std::fs::write(&path, &data).unwrap();
        let (mut parent, child) = UnixStream::pair().unwrap();
        let source = FileRange::open(&path).unwrap();
        let server = std::thread::spawn(move || {
            let mut cache = ReadAhead::new(source, 64 << 10, 32 << 10);
            serve(&mut parent, &mut cache).unwrap()
        });
        let mut relay = Relay::open(child).unwrap();
        assert_eq!(relay.size(), 200_000);
        let mut head = [0u8; 100];
        relay.read_exact(&mut head).unwrap();
        assert_eq!(head.to_vec(), data[..100].to_vec());
        assert_eq!(relay.seek(SeekFrom::End(-10)).unwrap(), 199_990);
        let mut tail = Vec::new();
        relay.read_to_end(&mut tail).unwrap();
        assert_eq!(tail, data[199_990..].to_vec());
        assert_eq!(relay.read(&mut head).unwrap(), 0, "end of object");
        assert!(relay.seek(SeekFrom::Current(-300_000)).is_err());
        drop(relay);
        let stats = server.join().unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
        assert_eq!(
            stats.requests, 2,
            "head and tail only: the middle was never fetched"
        );
        assert!(stats.bytes_fetched < 100_000);
    }
}
