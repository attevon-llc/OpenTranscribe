//! The DevicePcm arena on the fake device (part b).

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_gpu::fake::{FakeCopy, FakeDevice};
use ot_engine_gpu::pcm::{PAGE_BYTES, PAGE_SAMPLES};
use ot_engine_gpu::{
    ConsumerId, DevicePcm, Direction, GpuError, PcmArena, PinnedPool, TransferSink, Upload,
};
use proptest::prelude::*;

/// Sums every reported copy by direction.
#[derive(Default)]
struct Meter(Mutex<(u64, u64)>);

impl Meter {
    fn uploaded(&self) -> u64 {
        self.0.lock().unwrap_or_else(PoisonError::into_inner).0
    }
}

impl TransferSink for Meter {
    fn pinned_copy(&self, direction: Direction, bytes: u64) {
        let mut seen = self.0.lock().unwrap_or_else(PoisonError::into_inner);
        match direction {
            Direction::Upload => seen.0 += bytes,
            Direction::Download => seen.1 += bytes,
        }
    }
}

const ASR: ConsumerId = ConsumerId(1);
const DIAR: ConsumerId = ConsumerId(2);

fn pcm(dev: &Arc<FakeDevice>, arena: &Arc<PcmArena>, meter: &Arc<Meter>) -> DevicePcm<FakeDevice> {
    DevicePcm::new(
        Arc::clone(dev),
        Arc::clone(arena),
        &[ASR, DIAR],
        Arc::clone(meter) as Arc<dyn TransferSink>,
    )
}

fn samples(n: usize) -> Vec<i16> {
    (0..n).map(|i| (i % 65_521) as i16).collect()
}

/// Appends `audio` in blocks of `sizes` (cycled) through a pool of `block_bytes` blocks.
async fn append_all(
    dev: &Arc<FakeDevice>,
    meter: &Arc<Meter>,
    audio: &[i16],
    sizes: &[usize],
    block_bytes: usize,
) -> Result<DevicePcm<FakeDevice>, GpuError> {
    let pool = PinnedPool::<_, Upload>::new(Arc::clone(dev), block_bytes, 2)?;
    let arena = PcmArena::new(64 * PAGE_BYTES as u64);
    let mut pcm = pcm(dev, &arena, meter);
    let mut rest = audio;
    for size in sizes.iter().cycle() {
        if rest.is_empty() {
            break;
        }
        let (block, tail) = rest.split_at((*size).clamp(1, rest.len()));
        pcm.append(&pool, block).await?;
        rest = tail;
    }
    Ok(pcm)
}

fn runtime() -> std::io::Result<tokio::runtime::Runtime> {
    tokio::runtime::Builder::new_current_thread().build()
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(24))]

    /// For any block sizes, the uploads cover `[0, n)` in order, with no gap and no overlap,
    /// none crosses a page, and the pages hold the audio.
    #[test]
    fn each_sample_uploaded_exactly_once(
        n in 1usize..(2 * PAGE_SAMPLES + 50_000),
        sizes in prop::collection::vec(1usize..400_000, 1..6),
        block_samples in 1_000usize..300_000,
    ) {
        let dev = Arc::new(FakeDevice::default());
        let meter = Arc::new(Meter::default());
        let audio = samples(n);
        let pcm = runtime()?
            .block_on(append_all(&dev, &meter, &audio, &sizes, block_samples * 2))
            .map_err(|e| TestCaseError::fail(e.to_string()))?;
        let mut next = 0u64;
        for FakeCopy { direction, bytes, device_offset } in dev.copies() {
            prop_assert_eq!(direction, Direction::Upload);
            let in_page = (next % PAGE_SAMPLES as u64) as usize;
            prop_assert_eq!(device_offset, in_page * 2, "a gap or an overlap at sample {}", next);
            prop_assert!(device_offset + bytes <= PAGE_BYTES, "a copy crosses a page");
            next += bytes as u64 / 2;
        }
        prop_assert_eq!(next, n as u64);
        prop_assert_eq!(meter.uploaded(), 2 * n as u64);
        for (p, page) in audio.chunks(PAGE_SAMPLES).enumerate() {
            let held = pcm.page(p).unwrap().bytes();
            let expected: Vec<u8> = page.iter().flat_map(|s| s.to_le_bytes()).collect();
            prop_assert_eq!(&held[..expected.len()], &expected[..]);
        }
    }
}

#[test]
fn ratio_of_uploaded_to_pcm_bytes_is_at_most_1_05() {
    // A copy of whole blocks would upload page tails; only the samples are uploaded.
    let dev = Arc::new(FakeDevice::default());
    let meter = Arc::new(Meter::default());
    let n = PAGE_SAMPLES + 12_345;
    runtime()
        .unwrap()
        .block_on(append_all(&dev, &meter, &samples(n), &[7_000], 1 << 16))
        .unwrap();
    let ratio = meter.uploaded() as f64 / (2 * n) as f64;
    assert!(ratio <= 1.05, "uploaded {ratio}x the PCM");
}

type Rig = (
    PinnedPool<FakeDevice, Upload>,
    Arc<PcmArena>,
    DevicePcm<FakeDevice>,
);

/// An upload pool, an arena of eight pages and an empty PCM over them, on a fake device.
fn eight_page_rig() -> Result<Rig, GpuError> {
    let dev = Arc::new(FakeDevice::default());
    let meter = Arc::new(Meter::default());
    let pool = PinnedPool::<_, Upload>::new(Arc::clone(&dev), 1 << 20, 2)?;
    let arena = PcmArena::new(8 * PAGE_BYTES as u64);
    let pcm = pcm(&dev, &arena, &meter);
    Ok((pool, arena, pcm))
}

#[tokio::test(start_paused = true)]
async fn full_arena_blocks_append() {
    let dev = Arc::new(FakeDevice::default());
    let meter = Arc::new(Meter::default());
    let pool = PinnedPool::<_, Upload>::new(Arc::clone(&dev), 1 << 16, 2).unwrap();
    let arena = PcmArena::new(PAGE_BYTES as u64);
    let mut first = pcm(&dev, &arena, &meter);
    first.append(&pool, &samples(10)).await.unwrap();
    assert_eq!(arena.pages_in_use(), 1);

    // A second job needs a page the arena does not have: it waits, however long.
    let mut second = pcm(&dev, &arena, &meter);
    let block = samples(10);
    let waited = tokio::time::timeout(Duration::from_secs(3_600), second.append(&pool, &block));
    assert!(waited.await.is_err(), "append went past a full arena");

    // The first job's page goes back: the second proceeds.
    drop(first);
    let resumed = tokio::time::timeout(Duration::from_millis(1), second.append(&pool, &block));
    assert!(matches!(resumed.await, Ok(Ok(()))));
    assert_eq!(arena.pages_in_use(), 1);
}

#[tokio::test]
async fn advance_frees_pages_below_every_watermark() {
    let (pool, arena, mut pcm) = eight_page_rig().unwrap();
    pcm.append(&pool, &samples(3 * PAGE_SAMPLES)).await.unwrap();
    assert_eq!(arena.pages_in_use(), 3);

    // One consumer past two pages frees nothing while the other is still at the start.
    pcm.advance(ASR, 2 * PAGE_SAMPLES as u64 + 5);
    assert_eq!(arena.pages_in_use(), 3);
    pcm.advance(DIAR, PAGE_SAMPLES as u64 + 1);
    assert_eq!(arena.pages_in_use(), 2);
    assert!(pcm.page(0).is_none() && pcm.page(1).is_some());

    // A view reaching into a freed page is gone; one above it is not.
    assert!(pcm.view(10..PAGE_SAMPLES as u64 + 10).is_none());
    let view = pcm
        .view(PAGE_SAMPLES as u64..2 * PAGE_SAMPLES as u64 + 1)
        .unwrap();
    assert_eq!((view.first_page, view.pages.len()), (1, 2));
    assert!(
        pcm.view(0..3 * PAGE_SAMPLES as u64 + 1).is_none(),
        "past the appended samples"
    );

    // A watermark never moves back.
    pcm.advance(DIAR, 0);
    assert_eq!(arena.pages_in_use(), 2);
}

#[tokio::test]
async fn no_page_leaks_after_drop() {
    let (pool, arena, mut pcm) = eight_page_rig().unwrap();
    pcm.append(&pool, &samples(2 * PAGE_SAMPLES + 1))
        .await
        .unwrap();
    assert_eq!(arena.pages_in_use(), 3);
    let (_, through) = pcm.uploaded().unwrap();
    assert_eq!(through, 2 * PAGE_SAMPLES as u64 + 1);
    drop(pcm);
    assert_eq!(arena.pages_in_use(), 0);
}
