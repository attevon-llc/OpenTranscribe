//! No code path builds a whole-recording buffer: writing and reading back 20 minutes of audio
//! never makes one allocation of 4 MiB or more, and never holds a recording's worth of anonymous
//! memory. This is the only test in its binary, so the counting allocator sees nothing else.

use std::alloc::{GlobalAlloc, Layout, System};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use ot_engine_audio::spool::{PcmFormat, SpoolDir};

struct Counting;

static LARGEST: AtomicUsize = AtomicUsize::new(0);
static LIVE: AtomicUsize = AtomicUsize::new(0);
static PEAK: AtomicUsize = AtomicUsize::new(0);

// SAFETY: every method forwards to `System` unchanged; the counters only observe sizes.
unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        record(layout.size());
        // SAFETY: the caller upholds the `GlobalAlloc::alloc` contract, which `System` shares.
        unsafe { System.alloc(layout) }
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        LIVE.fetch_sub(layout.size(), Ordering::Relaxed);
        // SAFETY: `ptr` came from `System.alloc` with this layout (see `alloc`).
        unsafe { System.dealloc(ptr, layout) }
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        LIVE.fetch_sub(layout.size(), Ordering::Relaxed);
        record(new_size);
        // SAFETY: the caller upholds the `GlobalAlloc::realloc` contract, which `System` shares.
        unsafe { System.realloc(ptr, layout, new_size) }
    }
}

fn record(size: usize) {
    LARGEST.fetch_max(size, Ordering::Relaxed);
    let live = LIVE.fetch_add(size, Ordering::Relaxed) + size;
    PEAK.fetch_max(live, Ordering::Relaxed);
}

#[global_allocator]
static ALLOCATOR: Counting = Counting;

const BLOCK: usize = 16_000;
const SECONDS: usize = 20 * 60;

#[tokio::test]
async fn no_whole_file_vec() {
    let tmp = tempfile::tempdir().unwrap();
    let dir = SpoolDir::new(tmp.path().to_path_buf(), 1 << 32, Duration::from_secs(1));
    let block: Vec<i16> = (0..BLOCK).map(|i| (i % 2000) as i16).collect();
    let baseline_live = LIVE.load(Ordering::Relaxed);
    LARGEST.store(0, Ordering::Relaxed);
    PEAK.store(0, Ordering::Relaxed);

    let mut writer = dir.writer(PcmFormat::F32).unwrap();
    for _ in 0..SECONDS {
        writer.append(&block).await.unwrap();
    }
    let spool = writer.finish();
    // 76.8 MB on disk for the f32 spool; stream it back in 1 s pieces.
    let mut piece = vec![0f32; BLOCK];
    let mut sum = 0.0f64;
    for second in 0..SECONDS as u64 {
        let from = second * BLOCK as u64;
        spool
            .read_f32(from..from + BLOCK as u64, &mut piece)
            .unwrap();
        sum += f64::from(piece[1999]);
    }
    assert!(sum > 0.0);

    let file_bytes = SECONDS * BLOCK * 4;
    let largest = LARGEST.load(Ordering::Relaxed);
    let peak_growth = PEAK.load(Ordering::Relaxed).saturating_sub(baseline_live);
    assert!(
        largest < 4 << 20,
        "largest single allocation {largest} bytes"
    );
    assert!(
        peak_growth < file_bytes / 20,
        "peak anonymous growth {peak_growth} bytes against a {file_bytes} byte recording"
    );
}
