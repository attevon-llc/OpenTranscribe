//! The parent's serving loop: answer the child's read and size requests from the read-ahead
//! cache until the child closes the socket.

use std::io::{self, Read, Write};

use crate::proto::{Request, STATUS_ERROR, write_reply};
use crate::range::{FetchStats, RangeSource, ReadAhead};

/// Serves requests on `stream` until the peer closes it; returns the fetch counters.
///
/// A source failure is reported to the child as `STATUS_ERROR` (libav sees an I/O error) and the
/// loop continues, so the child decides whether to give up.
///
/// # Errors
/// Socket I/O failure.
pub fn serve<S: RangeSource>(
    stream: &mut (impl Read + Write),
    cache: &mut ReadAhead<S>,
) -> io::Result<FetchStats> {
    while let Some(request) = Request::read_from(stream)? {
        match request {
            Request::Size => match cache.size() {
                Ok(size) => write_reply(stream, i64::try_from(size).unwrap_or(i64::MAX), &[])?,
                Err(_) => write_reply(stream, STATUS_ERROR, &[])?,
            },
            Request::Read { offset, len } => match cache.read_at(offset, len as usize) {
                Ok(bytes) => write_reply(stream, bytes.len() as i64, &bytes)?,
                Err(_) => write_reply(stream, STATUS_ERROR, &[])?,
            },
        }
    }
    Ok(cache.stats())
}

#[cfg(test)]
mod tests {
    use std::os::unix::net::UnixStream;

    use super::*;
    use crate::proto::read_reply;
    use crate::range::SourceError;

    struct Counting(Vec<u8>);

    impl RangeSource for Counting {
        fn size(&mut self) -> Result<u64, SourceError> {
            Ok(self.0.len() as u64)
        }

        fn get(&mut self, offset: u64, len: usize) -> Result<Vec<u8>, SourceError> {
            let start = offset as usize;
            Ok(self
                .0
                .get(start..(start + len).min(self.0.len()))
                .unwrap_or_default()
                .to_vec())
        }
    }

    struct Broken;

    impl RangeSource for Broken {
        fn size(&mut self) -> Result<u64, SourceError> {
            Err(SourceError("down".into()))
        }

        fn get(&mut self, _: u64, _: usize) -> Result<Vec<u8>, SourceError> {
            Err(SourceError("down".into()))
        }
    }

    #[test]
    fn the_child_reads_and_sizes_over_the_socket_and_the_parent_reports_fetches() {
        let (mut parent, mut child) = UnixStream::pair().unwrap();
        let server = std::thread::spawn(move || {
            let mut cache = ReadAhead::new(Counting((0..100u8).collect()), 16, 8);
            serve(&mut parent, &mut cache).unwrap()
        });
        Request::Size.write_to(&mut child).unwrap();
        assert_eq!(read_reply(&mut child, false).unwrap().0, 100);
        Request::Read { offset: 10, len: 4 }
            .write_to(&mut child)
            .unwrap();
        assert_eq!(
            read_reply(&mut child, true).unwrap(),
            (4, vec![10, 11, 12, 13])
        );
        Request::Read {
            offset: 98,
            len: 10,
        }
        .write_to(&mut child)
        .unwrap();
        assert_eq!(read_reply(&mut child, true).unwrap(), (2, vec![98, 99]));
        drop(child);
        let stats = server.join().unwrap();
        assert_eq!(stats.requests, 2);
        assert_eq!(stats.bytes_fetched, 8 + 2);
    }

    #[test]
    fn a_failing_source_becomes_a_status_error_not_a_dead_parent() {
        let (mut parent, mut child) = UnixStream::pair().unwrap();
        let server = std::thread::spawn(move || {
            let mut cache = ReadAhead::new(Broken, 16, 8);
            serve(&mut parent, &mut cache).unwrap()
        });
        Request::Read { offset: 0, len: 4 }
            .write_to(&mut child)
            .unwrap();
        assert_eq!(read_reply(&mut child, true).unwrap().0, STATUS_ERROR);
        Request::Size.write_to(&mut child).unwrap();
        assert_eq!(read_reply(&mut child, false).unwrap().0, STATUS_ERROR);
        drop(child);
        server.join().unwrap();
    }
}
