//! A bounded read-ahead window over a [`MediaSource`].
//!
//! The decoder child asks for `(offset, len)` and the parent answers from here. The cache holds
//! one contiguous run of the object, fetched in `read`-sized pieces and never larger than
//! `window` bytes. A read that continues the run extends it; a read outside it starts a new run
//! there, so the interleaved video a demuxer skips (a `moov`-at-end MP4, a 5 GB file) is never
//! downloaded.
//!
//! A session may fetch at most [`FETCH_BUDGET_FACTOR`] times the object's size in total; past that
//! the read fails with `BudgetExceeded`, so seeking back and forth cannot turn into an endless
//! download.
//!
//! Sizes are clamped so that the bound always holds: `read <= window / 4`, which leaves room for
//! the chunk that straddles the read offset, the chunks the read still needs, and one fetch.

use std::collections::VecDeque;
use std::sync::Arc;

use bytes::{Bytes, BytesMut};

use crate::source::{FetchError, MediaSource};

/// Bytes a session may fetch, as a multiple of the object's size. A demuxer reads each byte about
/// once; the rest is seeks back to an index and the odd re-read of a window.
pub const FETCH_BUDGET_FACTOR: u64 = 4;

/// The read-ahead window.
pub struct RangeCache {
    source: Arc<dyn MediaSource>,
    size: u64,
    window: usize,
    read: usize,
    start: u64,
    chunks: VecDeque<Bytes>,
    held: usize,
    fetched: u64,
}

impl RangeCache {
    /// A cache holding at most `window` bytes, fetching `read` bytes at a time.
    ///
    /// # Errors
    /// [`FetchError::Transport`] when the source does not know its size.
    pub fn new(
        source: Arc<dyn MediaSource>,
        window: usize,
        read: usize,
    ) -> Result<Self, FetchError> {
        let size = source
            .len()
            .ok_or_else(|| FetchError::Transport("the source has no known size".into()))?;
        let window = window.max(4);
        Ok(Self {
            source,
            size,
            read: read.clamp(1, window / 4),
            window,
            start: 0,
            chunks: VecDeque::new(),
            held: 0,
            fetched: 0,
        })
    }

    /// Size of the object.
    pub fn size(&self) -> u64 {
        self.size
    }

    /// The largest read one call serves (the effective `read_chunk_mib`).
    pub fn max_read(&self) -> usize {
        self.read
    }

    /// Bytes held right now; never above the window.
    pub fn resident(&self) -> usize {
        self.held
    }

    /// Up to `len` bytes at `offset` (at most [`max_read`](Self::max_read)); fewer only at the
    /// end of the object, empty at or past it.
    ///
    /// # Errors
    /// [`FetchError`] from the source.
    pub async fn read_at(&mut self, offset: u64, len: u32) -> Result<Bytes, FetchError> {
        let len = usize::try_from(len).unwrap_or(usize::MAX).min(self.read);
        if len == 0 || offset >= self.size {
            return Ok(Bytes::new());
        }
        let end = offset.saturating_add(len as u64).min(self.size);
        if offset < self.start || offset > self.start + self.held as u64 {
            self.chunks.clear();
            self.held = 0;
            self.start = offset;
        }
        while self.start + (self.held as u64) < end {
            self.extend(offset).await?;
        }
        Ok(self.copy_out(offset, end))
    }

    /// Fetches the next `read` bytes after the run, evicting chunks that end before `keep_from`
    /// to stay inside the window.
    async fn extend(&mut self, keep_from: u64) -> Result<(), FetchError> {
        let at = self.start + self.held as u64;
        let want = (self.read as u64).min(self.size - at) as usize;
        while self.held + want > self.window {
            let Some(front) = self.chunks.front() else {
                break;
            };
            if self.start + front.len() as u64 > keep_from {
                break;
            }
            self.start += front.len() as u64;
            self.held -= front.len();
            self.chunks.pop_front();
        }
        if self.fetched.saturating_add(want as u64) > self.size.saturating_mul(FETCH_BUDGET_FACTOR)
        {
            return Err(FetchError::BudgetExceeded);
        }
        let chunk = self
            .source
            .read_at(at, u32::try_from(want).unwrap_or(u32::MAX))
            .await?;
        if chunk.is_empty() || chunk.len() > want {
            return Err(FetchError::Transport(
                "the source returned an unexpected length".into(),
            ));
        }
        self.fetched += chunk.len() as u64;
        self.held += chunk.len();
        self.chunks.push_back(chunk);
        Ok(())
    }

    fn copy_out(&self, offset: u64, end: u64) -> Bytes {
        let mut out = BytesMut::with_capacity((end - offset) as usize);
        let mut at = self.start;
        for chunk in &self.chunks {
            let chunk_end = at + chunk.len() as u64;
            if chunk_end > offset && at < end {
                let from = offset.saturating_sub(at) as usize;
                let to = (end.min(chunk_end) - at) as usize;
                out.extend_from_slice(&chunk[from..to]);
            }
            at = chunk_end;
        }
        out.freeze()
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicU64, Ordering};

    use super::*;

    /// A source over a pattern that counts what is fetched.
    struct Pattern {
        size: u64,
        fetched: AtomicU64,
        calls: AtomicU64,
    }

    impl Pattern {
        fn new(size: u64) -> Arc<Self> {
            Arc::new(Self {
                size,
                fetched: AtomicU64::new(0),
                calls: AtomicU64::new(0),
            })
        }
    }

    fn byte(i: u64) -> u8 {
        (i.wrapping_mul(2_654_435_761) >> 5) as u8
    }

    #[async_trait::async_trait]
    impl MediaSource for Pattern {
        fn len(&self) -> Option<u64> {
            Some(self.size)
        }
        async fn read_at(&self, offset: u64, len: u32) -> Result<Bytes, FetchError> {
            let end = (offset + u64::from(len)).min(self.size);
            let out: Vec<u8> = (offset.min(end)..end).map(byte).collect();
            self.fetched.fetch_add(out.len() as u64, Ordering::SeqCst);
            self.calls.fetch_add(1, Ordering::SeqCst);
            Ok(Bytes::from(out))
        }
    }

    fn expect(offset: u64, len: usize, size: u64) -> Vec<u8> {
        (offset..(offset + len as u64).min(size))
            .map(byte)
            .collect()
    }

    #[tokio::test]
    async fn sequential_reads_are_served_from_read_sized_fetches() {
        let src = Pattern::new(1000);
        let mut cache = RangeCache::new(src.clone(), 64, 16).unwrap();
        for i in 0..20u64 {
            assert_eq!(
                &cache.read_at(i * 8, 8).await.unwrap()[..],
                &expect(i * 8, 8, 1000)[..]
            );
        }
        assert_eq!(src.fetched.load(Ordering::SeqCst), 160);
        assert_eq!(src.calls.load(Ordering::SeqCst), 10);
    }

    #[tokio::test]
    async fn gap_larger_than_window_is_skipped() {
        let src = Pattern::new(10_000);
        let mut cache = RangeCache::new(src.clone(), 64, 16).unwrap();
        cache.read_at(0, 8).await.unwrap();
        assert_eq!(
            &cache.read_at(5_000, 8).await.unwrap()[..],
            &expect(5_000, 8, 10_000)[..]
        );
        assert_eq!(
            src.fetched.load(Ordering::SeqCst),
            32,
            "the 5 000 skipped bytes were never fetched"
        );
    }

    #[tokio::test]
    async fn a_short_backward_seek_hits_and_a_long_one_refetches() {
        let src = Pattern::new(1000);
        let mut cache = RangeCache::new(src.clone(), 64, 16).unwrap();
        for off in [0, 16, 32] {
            cache.read_at(off, 16).await.unwrap();
        }
        let calls = src.calls.load(Ordering::SeqCst);
        assert_eq!(
            &cache.read_at(20, 8).await.unwrap()[..],
            &expect(20, 8, 1000)[..]
        );
        assert_eq!(src.calls.load(Ordering::SeqCst), calls);
        cache.read_at(500, 8).await.unwrap();
        cache.read_at(0, 8).await.unwrap();
        assert!(src.calls.load(Ordering::SeqCst) > calls);
    }

    #[tokio::test]
    async fn the_end_clips_and_a_read_past_it_is_empty() {
        let mut cache = RangeCache::new(Pattern::new(100), 64, 16).unwrap();
        assert_eq!(
            &cache.read_at(95, 16).await.unwrap()[..],
            &expect(95, 16, 100)[..]
        );
        assert!(cache.read_at(100, 4).await.unwrap().is_empty());
    }

    #[tokio::test]
    async fn seeking_back_and_forth_cannot_download_more_than_a_few_times_the_object() {
        let src = Pattern::new(1000);
        let mut cache = RangeCache::new(src.clone(), 64, 16).unwrap();
        let mut ended = None;
        for round in 0..10_000u64 {
            let offset = if round % 2 == 0 { 0 } else { 500 };
            if let Err(error) = cache.read_at(offset, 8).await {
                ended = Some(error);
                break;
            }
        }
        assert!(
            matches!(ended, Some(FetchError::BudgetExceeded)),
            "{ended:?}"
        );
        assert!(src.fetched.load(Ordering::SeqCst) <= 4 * 1000);
    }

    mod props {
        use proptest::prelude::*;

        use super::*;

        proptest! {
            #[test]
            fn range_cache_is_bounded(
                size in 1u64..4000,
                window in 8usize..256,
                read in 1usize..128,
                reads in proptest::collection::vec((0u64..4200, 0u32..200), 1..60),
            ) {
                let rt = tokio::runtime::Builder::new_current_thread().build().unwrap();
                rt.block_on(async {
                    let mut cache = RangeCache::new(Pattern::new(size), window, read).unwrap();
                    for (offset, len) in reads {
                        let got = match cache.read_at(offset, len).await {
                            Ok(got) => got,
                            // random seeks may legitimately spend the fetch budget of a tiny object
                            Err(FetchError::BudgetExceeded) => break,
                            Err(other) => return Err(TestCaseError::fail(format!("{other:?}"))),
                        };
                        let want_len = (len as usize).min(cache.max_read());
                        prop_assert_eq!(&got[..], &expect(offset, want_len, size)[..]);
                        prop_assert!(cache.resident() <= window.max(4), "held {} > window {}", cache.resident(), window);
                    }
                    Ok(())
                })?;
            }
        }
    }
}
