//! Bounded read-ahead over ranged GETs: the parent side of design (a) of S13.
//!
//! The libav child asks for `(offset, len)` through a socketpair; this cache answers from one
//! contiguous window (8 MiB by default) filled by reads of at least 4 MiB. A forward seek past the
//! window fetches only the new range, so interleaved video the child skips is never downloaded.

/// A source of byte ranges (an object behind a presigned URL, or a file in tests).
pub trait RangeSource {
    /// Total object size in bytes.
    ///
    /// # Errors
    /// Transport failure.
    fn size(&mut self) -> Result<u64, SourceError>;

    /// Up to `len` bytes starting at `offset`.
    ///
    /// # Errors
    /// Transport failure.
    fn get(&mut self, offset: u64, len: usize) -> Result<Vec<u8>, SourceError>;
}

/// A range source failure.
#[derive(Debug, thiserror::Error)]
#[error("range source: {0}")]
pub struct SourceError(pub String);

/// What the cache fetched and served.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, serde::Serialize)]
pub struct FetchStats {
    /// Bytes requested from the source.
    pub bytes_fetched: u64,
    /// Ranged requests issued.
    pub requests: u64,
    /// Reads answered without touching the source.
    pub hits: u64,
}

/// Default window and read sizes from the plan.
pub const DEFAULT_WINDOW: usize = 8 << 20;
/// Default minimum fetch size.
pub const DEFAULT_READ: usize = 4 << 20;

/// The read-ahead cache.
pub struct ReadAhead<S> {
    source: S,
    window: usize,
    read: usize,
    start: u64,
    buf: Vec<u8>,
    size: Option<u64>,
    stats: FetchStats,
}

impl<S: RangeSource> ReadAhead<S> {
    /// A cache holding at most `window` bytes, fetching at least `read` bytes per request.
    pub fn new(source: S, window: usize, read: usize) -> Self {
        Self {
            source,
            window,
            read: read.min(window),
            start: 0,
            buf: Vec::new(),
            size: None,
            stats: FetchStats::default(),
        }
    }

    /// Fetch counters so far.
    pub fn stats(&self) -> FetchStats {
        self.stats
    }

    /// Object size, asked of the source once.
    ///
    /// # Errors
    /// Transport failure.
    pub fn size(&mut self) -> Result<u64, SourceError> {
        if let Some(size) = self.size {
            return Ok(size);
        }
        let size = self.source.size()?;
        self.size = Some(size);
        Ok(size)
    }

    /// Up to `len` bytes at `offset`; fewer (or none) at the end of the object.
    ///
    /// # Errors
    /// Transport failure.
    pub fn read_at(&mut self, offset: u64, len: usize) -> Result<Vec<u8>, SourceError> {
        let size = self.size()?;
        if offset >= size || len == 0 {
            return Ok(Vec::new());
        }
        let end = (offset + len as u64).min(size);
        let cache_end = self.start + self.buf.len() as u64;
        if !self.buf.is_empty() && offset >= self.start && end <= cache_end {
            self.stats.hits += 1;
        } else {
            if !self.buf.is_empty() && offset >= self.start && offset <= cache_end {
                // the read continues the cached range: fetch only what is missing
                let missing = (end - cache_end) as usize;
                self.fetch_append(cache_end, missing.max(self.read), size)?;
            } else {
                self.buf.clear();
                self.start = offset;
                self.fetch_append(offset, ((end - offset) as usize).max(self.read), size)?;
            }
            if self.buf.len() > self.window {
                let drop = (self.buf.len() - self.window).min((offset - self.start) as usize);
                self.buf.drain(..drop);
                self.start += drop as u64;
            }
        }
        let from = (offset - self.start) as usize;
        let to = (from + (end - offset) as usize).min(self.buf.len());
        Ok(self.buf[from..to].to_vec())
    }

    fn fetch_append(&mut self, at: u64, len: usize, size: u64) -> Result<(), SourceError> {
        let len = len.min((size - at) as usize);
        let data = self.source.get(at, len)?;
        self.stats.bytes_fetched += data.len() as u64;
        self.stats.requests += 1;
        self.buf.extend(data);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Memory {
        data: Vec<u8>,
        size_calls: u32,
    }

    impl Memory {
        fn new(len: usize) -> Self {
            Self {
                data: (0..len).map(|i| (i % 251) as u8).collect(),
                size_calls: 0,
            }
        }
    }

    impl RangeSource for Memory {
        fn size(&mut self) -> Result<u64, SourceError> {
            self.size_calls += 1;
            Ok(self.data.len() as u64)
        }

        fn get(&mut self, offset: u64, len: usize) -> Result<Vec<u8>, SourceError> {
            let start = offset as usize;
            let end = (start + len).min(self.data.len());
            Ok(self.data.get(start..end).unwrap_or_default().to_vec())
        }
    }

    fn expected(offset: usize, len: usize) -> Vec<u8> {
        (offset..offset + len).map(|i| (i % 251) as u8).collect()
    }

    #[test]
    fn sequential_small_reads_are_served_from_read_sized_fetches() {
        let mut cache = ReadAhead::new(Memory::new(100), 8, 4);
        for i in 0..10 {
            assert_eq!(
                cache.read_at(i * 2, 2).unwrap(),
                expected(i as usize * 2, 2)
            );
        }
        let stats = cache.stats();
        assert_eq!(
            (stats.requests, stats.bytes_fetched, stats.hits),
            (5, 20, 5)
        );
    }

    #[test]
    fn a_forward_jump_past_the_window_fetches_only_the_new_range() {
        let mut cache = ReadAhead::new(Memory::new(100), 8, 4);
        cache.read_at(0, 2).unwrap();
        assert_eq!(cache.read_at(50, 2).unwrap(), expected(50, 2));
        assert_eq!(
            cache.stats().bytes_fetched,
            8,
            "the 46 skipped bytes were never requested"
        );
    }

    #[test]
    fn a_short_backward_seek_hits_and_a_long_one_refetches() {
        let mut cache = ReadAhead::new(Memory::new(100), 8, 4);
        for off in [0, 4, 8] {
            cache.read_at(off, 4).unwrap();
        }
        let before = cache.stats().requests;
        assert_eq!(cache.read_at(5, 2).unwrap(), expected(5, 2));
        assert_eq!(cache.stats().requests, before, "inside the window");
        assert_eq!(cache.read_at(0, 2).unwrap(), expected(0, 2));
        assert_eq!(
            cache.stats().requests,
            before + 1,
            "behind the window start"
        );
    }

    #[test]
    fn reads_spanning_the_cache_end_fetch_only_the_missing_tail() {
        let mut cache = ReadAhead::new(Memory::new(100), 16, 4);
        cache.read_at(0, 4).unwrap();
        assert_eq!(cache.read_at(2, 6).unwrap(), expected(2, 6));
        assert_eq!(cache.stats().bytes_fetched, 8);
    }

    #[test]
    fn the_end_of_the_object_clips_and_size_is_asked_once() {
        let mut cache = ReadAhead::new(Memory::new(100), 8, 4);
        assert_eq!(cache.read_at(98, 10).unwrap(), expected(98, 2));
        assert!(cache.read_at(100, 4).unwrap().is_empty());
        assert_eq!(cache.size().unwrap(), 100);
        assert_eq!(cache.size().unwrap(), 100);
        assert_eq!(cache.source.size_calls, 1);
    }
}
