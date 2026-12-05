//! Pinned staging on the fake device (plan section 10.5, part a).

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_gpu::fake::FakeDevice;
use ot_engine_gpu::{
    DeviceBackend, Direction, Download, GpuError, PinnedPool, TransferSink, Upload,
};

/// Records every reported copy.
#[derive(Default)]
struct Meter(Mutex<Vec<(Direction, u64)>>);

impl Meter {
    fn seen(&self) -> Vec<(Direction, u64)> {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }
}

impl TransferSink for Meter {
    fn pinned_copy(&self, direction: Direction, bytes: u64) {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push((direction, bytes));
    }
}

#[test]
fn pool_allocates_every_block_once() {
    let dev = Arc::new(FakeDevice::default());
    let pool = PinnedPool::<_, Upload>::new(Arc::clone(&dev), 64, 3).unwrap();
    assert_eq!(dev.pinned_allocations(), 3);
    assert_eq!(pool.available(), 3);
    assert!(matches!(
        PinnedPool::<_, Upload>::new(Arc::clone(&dev), 64, 0),
        Err(GpuError::EmptyPool)
    ));
}

#[tokio::test(start_paused = true)]
async fn pool_applies_backpressure() {
    let dev = Arc::new(FakeDevice::default());
    let pool = PinnedPool::<_, Upload>::new(dev, 16, 2).unwrap();
    let first = pool.acquire().await.unwrap();
    let _second = pool.acquire().await.unwrap();
    assert_eq!(pool.available(), 0);

    // With both blocks out, a third acquire does not complete, however long it waits.
    let waited = tokio::time::timeout(Duration::from_secs(3_600), pool.acquire()).await;
    assert!(waited.is_err(), "acquire completed with every block in use");

    // Releasing one lets it through.
    drop(first);
    let third = tokio::time::timeout(Duration::from_millis(1), pool.acquire()).await;
    assert!(matches!(third, Ok(Ok(_))));
}

#[tokio::test]
async fn upload_and_download_round_trip_through_the_device() {
    let dev = Arc::new(FakeDevice::default());
    let up = PinnedPool::<_, Upload>::new(Arc::clone(&dev), 8, 1).unwrap();
    let down = PinnedPool::<_, Download>::new(Arc::clone(&dev), 8, 1).unwrap();
    let meter = Meter::default();
    let mut device = dev.alloc(16).unwrap();

    let mut block = up.acquire().await.unwrap();
    block.fill_from(&[1, 2, 3, 4, 5]).unwrap();
    let event = block.upload(&mut device, 10, &meter).unwrap();
    dev.synchronize(&event).unwrap();
    drop(block);

    let mut block = down.acquire().await.unwrap();
    let event = block.download(&device, 9..15, &meter).unwrap();
    dev.synchronize(&event).unwrap();
    assert_eq!(block.as_slice().unwrap(), [0, 1, 2, 3, 4, 5]);
}

#[tokio::test]
async fn copies_out_of_bounds_are_refused_and_not_metered() {
    let dev = Arc::new(FakeDevice::default());
    let up = PinnedPool::<_, Upload>::new(Arc::clone(&dev), 8, 1).unwrap();
    let meter = Meter::default();
    let mut device = dev.alloc(4).unwrap();
    let mut block = up.acquire().await.unwrap();
    assert!(matches!(
        block.fill_from(&[0; 9]),
        Err(GpuError::CopyOutOfBounds { .. })
    ));
    block.fill_from(&[7; 3]).unwrap();
    assert!(matches!(
        block.upload(&mut device, 2, &meter),
        Err(GpuError::CopyOutOfBounds { .. })
    ));
    assert!(meter.seen().is_empty());
    assert!(dev.copies().is_empty());
}

#[tokio::test]
async fn every_transfer_is_metered_as_pinned() {
    let dev = Arc::new(FakeDevice::default());
    let up = PinnedPool::<_, Upload>::new(Arc::clone(&dev), 32, 2).unwrap();
    let down = PinnedPool::<_, Download>::new(Arc::clone(&dev), 32, 2).unwrap();
    let meter = Meter::default();
    let mut device = dev.alloc(256).unwrap();

    for (i, len) in [32usize, 7, 1, 20].into_iter().enumerate() {
        let mut block = up.acquire().await.unwrap();
        block
            .fill_from(&vec![u8::try_from(i).unwrap(); len])
            .unwrap();
        block.upload(&mut device, i * 32, &meter).unwrap();
    }
    for start in [0usize, 64, 100] {
        let mut block = down.acquire().await.unwrap();
        block.download(&device, start..start + 16, &meter).unwrap();
    }

    // The device's own log is the ground truth: every copy it performed was reported, with
    // its direction and size, and nothing else was.
    let performed: Vec<_> = dev
        .copies()
        .iter()
        .map(|c| (c.direction, c.bytes as u64))
        .collect();
    assert_eq!(performed.len(), 7);
    assert_eq!(meter.seen(), performed);
}
