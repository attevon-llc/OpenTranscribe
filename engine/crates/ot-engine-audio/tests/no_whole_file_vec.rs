//! No code path builds a whole-recording buffer: decoding an hour of audio (four in the wave) from the fake child
//! into a spool never makes one allocation of 4 MiB or more, and never holds a recording's worth
//! of anonymous memory. The only test in its binary, so the counting allocator sees nothing else.

mod common;

use std::alloc::{GlobalAlloc, Layout, System};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use object_store::memory::InMemory;
use object_store::path::Path as ObjectPath;
use object_store::{ObjectStore, ObjectStoreExt as _, PutPayload};
use ot_engine_audio::decoder::Decoder;
use ot_engine_audio::ingest::{DecodeParams, Ingest, IngestConfig, JobHandle, SourceSpec};
use ot_engine_audio::metrics::NoMetrics;
use ot_engine_audio::source::HttpTimeouts;
use ot_engine_audio::spool::{PcmFormat, SpoolDir};
use ot_engine_audio::ssrf::SsrfPolicy;
use ot_engine_core::AudioSeconds;
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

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

/// One hour by default; the wave sets `OT_NO_WHOLE_FILE_HOURS=4` (the peak does not depend on it).
fn blocks() -> u64 {
    let hours = std::env::var("OT_NO_WHOLE_FILE_HOURS")
        .ok()
        .and_then(|h| h.parse().ok())
        .unwrap_or(1);
    hours * 3600
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn no_whole_file_vec() {
    let scratch = tempfile::tempdir().unwrap();
    let spool_dir = tempfile::tempdir().unwrap();
    let store = Arc::new(InMemory::new());
    store
        .put(
            &ObjectPath::from("a.mp4"),
            PutPayload::from(vec![0u8; 1000]),
        )
        .await
        .unwrap();
    let recorder = Arc::new(common::Recorder::default());
    let total_blocks = blocks();
    let blocks = total_blocks.to_string();
    let decoder: Arc<dyn Decoder> = Arc::new(common::decoder(&["synthetic", &blocks], &recorder));
    let cfg = IngestConfig {
        scratch_root: scratch.path().to_path_buf(),
        upload_root: None,
        ssrf: Arc::new(SsrfPolicy::default()),
        http: HttpTimeouts {
            connect: Duration::from_secs(1),
            read: Duration::from_secs(1),
            total: Duration::from_secs(2),
            max_retries: 0,
        },
        object_store: Some(store as Arc<dyn ObjectStore>),
        min_rt_factor: 20.0,
        unknown_duration: AudioSeconds(3600.0),
        address_space_mib: 1024,
        wall_clock: Duration::from_secs(600),
        max_samples: u64::MAX,
    };
    let spool = SpoolDir::new(
        spool_dir.path().to_path_buf(),
        8 << 30,
        Duration::from_secs(5),
    );
    let ingest = Ingest::new(cfg, decoder, spool, Arc::new(NoMetrics));
    let job = JobHandle {
        cancel: CancellationToken::new(),
        deadline: Instant::now() + Duration::from_secs(600),
        progress: Box::new(|_| {}),
        correct_duration: Box::new(|_| {}),
    };

    let baseline_live = LIVE.load(Ordering::Relaxed);
    LARGEST.store(0, Ordering::Relaxed);
    PEAK.store(0, Ordering::Relaxed);
    let spec = SourceSpec::Object {
        key: "a.mp4".into(),
        version: None,
    };
    let fetched = ingest.fetch(&spec, &job).await.unwrap();
    let params = DecodeParams {
        audio_stream_index: 0,
        declared_duration: None,
        spool_format: PcmFormat::S16,
    };
    let decoded = ingest.decode(fetched, params, &job).await.unwrap();

    let file_bytes = (total_blocks * 16_000 * 2) as usize;
    assert_eq!(decoded.spool.len_samples(), total_blocks * 16_000);
    let largest = LARGEST.load(Ordering::Relaxed);
    let peak_growth = PEAK.load(Ordering::Relaxed).saturating_sub(baseline_live);
    assert!(
        largest < 4 << 20,
        "largest single allocation {largest} bytes"
    );
    assert!(
        peak_growth < file_bytes / 100,
        "peak anonymous growth {peak_growth} bytes against a {file_bytes} byte recording"
    );
}
