//! The spool round-trips PCM exactly, reads in either format, follows its writer and obeys its
//! directory budget.

#![expect(
    clippy::unwrap_used,
    reason = "the shared helpers assert by panicking, like the tests"
)]

use std::time::Duration;

use ot_engine_audio::spool::{PcmFormat, PcmSpool, SpoolDir, SpoolError};
use proptest::prelude::*;

fn dir(max_bytes: u64) -> (tempfile::TempDir, SpoolDir) {
    let tmp = tempfile::tempdir().unwrap();
    let spool_dir = SpoolDir::new(
        tmp.path().to_path_buf(),
        max_bytes,
        Duration::from_millis(300),
    );
    (tmp, spool_dir)
}

async fn write(spool_dir: &SpoolDir, format: PcmFormat, blocks: &[Vec<i16>]) -> PcmSpool {
    let mut writer = spool_dir.writer(format).unwrap();
    for block in blocks {
        writer.append(block).await.unwrap();
    }
    writer.finish()
}

proptest! {
    #[test]
    fn spool_round_trips(
        blocks in proptest::collection::vec(proptest::collection::vec(any::<i16>(), 0..300), 0..12),
        f32_format in any::<bool>(),
        start_frac in 0.0f64..1.0,
    ) {
        let rt = tokio::runtime::Builder::new_current_thread().enable_time().build().unwrap();
        rt.block_on(async {
            let (_tmp, spool_dir) = dir(1 << 24);
            let format = if f32_format { PcmFormat::F32 } else { PcmFormat::S16 };
            let spool = write(&spool_dir, format, &blocks).await;
            let all: Vec<i16> = blocks.concat();
            prop_assert_eq!(spool.len_samples(), all.len() as u64);
            let from = (start_frac * all.len() as f64) as usize;
            let mut s16 = vec![0i16; all.len() - from];
            spool.read_s16(from as u64..all.len() as u64, &mut s16).unwrap();
            prop_assert_eq!(&s16[..], &all[from..]);
            let mut f32s = vec![0f32; all.len() - from];
            spool.read_f32(from as u64..all.len() as u64, &mut f32s).unwrap();
            let expected: Vec<f32> = all[from..].iter().map(|&x| f32::from(x) / 32768.0).collect();
            prop_assert_eq!(&f32s[..], &expected[..]);
            Ok(())
        })?;
    }
}

#[tokio::test]
async fn map_f32_is_a_zero_copy_view_of_an_f32_spool_and_an_error_on_s16() {
    let (_tmp, spool_dir) = dir(1 << 24);
    let samples: Vec<i16> = (-500..500).collect();
    let f32_spool = write(&spool_dir, PcmFormat::F32, std::slice::from_ref(&samples)).await;
    let map = f32_spool.map_f32().unwrap();
    let expected: Vec<f32> = samples.iter().map(|&x| f32::from(x) / 32768.0).collect();
    assert_eq!(&map[..], &expected[..]);
    let s16_spool = write(&spool_dir, PcmFormat::S16, &[samples]).await;
    assert!(s16_spool.map_f32().is_err());
    let empty = write(&spool_dir, PcmFormat::F32, &[]).await;
    assert!(empty.map_f32().unwrap().is_empty());
}

#[tokio::test]
async fn reads_outside_the_recording_or_with_a_wrong_buffer_are_errors() {
    let (_tmp, spool_dir) = dir(1 << 24);
    let spool = write(&spool_dir, PcmFormat::S16, &[vec![1, 2, 3, 4]]).await;
    let mut out = [0i16; 3];
    assert!(spool.read_s16(2..5, &mut out).is_err(), "past the end");
    assert!(
        spool.read_s16(0..2, &mut out).is_err(),
        "buffer length differs"
    );
    assert!(spool.read_s16(0..3, &mut out).is_ok());
}

#[tokio::test]
async fn spool_is_unlinked_on_drop() {
    let (tmp, spool_dir) = dir(1 << 24);
    let spool = write(&spool_dir, PcmFormat::S16, &[vec![7; 1000]]).await;
    // O_TMPFILE leaves no directory entry at all, and a fallback file is unlinked at creation.
    assert_eq!(std::fs::read_dir(tmp.path()).unwrap().count(), 0);
    let before = spool_dir.available_bytes();
    drop(spool);
    assert!(
        spool_dir.available_bytes() > before,
        "the budget came back with the last handle"
    );
}

#[tokio::test]
async fn spool_budget_applies_backpressure() {
    // 16 KiB budget: one 12 KiB spool fits, a second one has to wait for the first to drop.
    let (_tmp, spool_dir) = dir(16 * 1024);
    let first = write(&spool_dir, PcmFormat::S16, &[vec![1; 6 * 1024]]).await;
    let mut second = spool_dir.writer(PcmFormat::S16).unwrap();
    let waiting = {
        let block = vec![2i16; 6 * 1024];
        tokio::time::timeout(Duration::from_millis(50), second.append(&block)).await
    };
    assert!(
        waiting.is_err(),
        "the second writer waits instead of failing"
    );
    drop(first);
    second.append(&vec![2i16; 6 * 1024]).await.unwrap();
    assert_eq!(second.finish().len_samples(), 6 * 1024);
}

#[tokio::test]
async fn a_budget_that_never_frees_times_out_and_an_oversize_job_is_refused() {
    let (_tmp, spool_dir) = dir(8 * 1024);
    let hog = write(&spool_dir, PcmFormat::S16, &[vec![1; 3 * 1024]]).await;
    let mut writer = spool_dir.writer(PcmFormat::S16).unwrap();
    let err = writer.append(&vec![0i16; 3 * 1024]).await.unwrap_err();
    assert!(matches!(err, SpoolError::BudgetTimeout), "{err:?}");
    let err = writer.append(&vec![0i16; 8 * 1024]).await.unwrap_err();
    assert!(matches!(err, SpoolError::TooLarge), "{err:?}");
    drop(hog);
}

#[tokio::test]
async fn a_reader_follows_the_writer_and_ends_when_it_finishes() {
    let (_tmp, spool_dir) = dir(1 << 24);
    let mut writer = spool_dir.writer(PcmFormat::S16).unwrap();
    let mut reader = writer.reader();
    let consumer = tokio::spawn(async move {
        let mut got = Vec::new();
        let mut buf = [0f32; 64];
        loop {
            let n = reader.next_f32(&mut buf).await.unwrap();
            if n == 0 {
                return got;
            }
            got.extend_from_slice(&buf[..n]);
        }
    });
    for i in 0..5i16 {
        writer.append(&[i * 100; 40]).await.unwrap();
        tokio::task::yield_now().await;
    }
    let spool = writer.finish();
    let got = consumer.await.unwrap();
    assert_eq!(got.len() as u64, spool.len_samples());
    assert_eq!(got[40], 100.0 / 32768.0);
}

#[tokio::test]
async fn a_dropped_writer_fails_its_reader() {
    let (_tmp, spool_dir) = dir(1 << 24);
    let writer = spool_dir.writer(PcmFormat::S16).unwrap();
    let mut reader = writer.reader();
    drop(writer);
    let mut buf = [0f32; 8];
    assert!(reader.next_f32(&mut buf).await.is_err());
}

#[tokio::test]
async fn pcm_read_follows_the_writer_watermark_and_refuses_past_it() {
    use ot_engine_audio::spool::{PcmError, PcmRead};

    let (_tmp, spool_dir) = dir(1 << 20);
    let mut writer = spool_dir.writer(PcmFormat::S16).unwrap();
    let reader = writer.reader();
    assert_eq!((reader.watermark(), reader.is_complete()), (0, false));

    writer.append(&[100, -200, 300]).await.unwrap();
    assert_eq!((reader.watermark(), reader.is_complete()), (3, false));
    let mut s16 = [0i16; 2];
    reader.read_s16(1..3, &mut s16).unwrap();
    assert_eq!(s16, [-200, 300]);
    let mut beyond = [0f32; 2];
    assert!(matches!(
        reader.read_f32(2..4, &mut beyond),
        Err(PcmError::NotReady {
            start: 2,
            end: 4,
            watermark: 3
        })
    ));
    let mut short = [0f32; 1];
    assert!(matches!(
        reader.read_f32(0..2, &mut short),
        Err(PcmError::Length { buffer: 1, .. })
    ));

    writer.append(&[400]).await.unwrap();
    reader.read_f32(2..4, &mut beyond).unwrap();
    assert_eq!(beyond, [300.0 / 32768.0, 400.0 / 32768.0]);

    let spool = writer.finish();
    assert_eq!((reader.watermark(), reader.is_complete()), (4, true));
    assert_eq!((spool.watermark(), spool.is_complete()), (4, true));
    let mut all = [0i16; 4];
    PcmRead::read_s16(&spool, 0..4, &mut all).unwrap();
    assert_eq!(all, [100, -200, 300, 400]);
    assert!(matches!(
        PcmRead::read_s16(&spool, 3..5, &mut s16),
        Err(PcmError::NotReady { .. })
    ));
}

/// A blocking-pool thread waits on the writer's signal: it wakes for a block, for the end, and
/// for the writer being dropped, and gives up at its timeout.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_blocking_reader_waits_for_the_writer_for_a_bounded_time() {
    use ot_engine_audio::spool::{PcmRead, Wait};

    let (_tmp, spool_dir) = dir(1 << 24);
    let mut writer = spool_dir.writer(PcmFormat::S16).unwrap();
    let reader = std::sync::Arc::new(writer.reader());
    let wait = |seen: u64, ms: u64| {
        let reader = std::sync::Arc::clone(&reader);
        tokio::task::spawn_blocking(move || {
            reader
                .wait_for_more(seen, Duration::from_millis(ms))
                .unwrap()
        })
    };

    assert_eq!(wait(0, 30).await.unwrap(), Wait::TimedOut);

    let waiting = wait(0, 5_000);
    writer.append(&[1, 2, 3]).await.unwrap();
    assert_eq!(waiting.await.unwrap(), Wait::Ready);
    assert_eq!(wait(2, 30).await.unwrap(), Wait::Ready, "already past 2");
    assert_eq!(wait(3, 30).await.unwrap(), Wait::TimedOut);

    let waiting = wait(3, 5_000);
    let _spool = writer.finish();
    assert_eq!(
        waiting.await.unwrap(),
        Wait::Ready,
        "complete ends the wait"
    );

    let writer = spool_dir.writer(PcmFormat::S16).unwrap();
    let reader = std::sync::Arc::new(writer.reader());
    let waiting = {
        let reader = std::sync::Arc::clone(&reader);
        tokio::task::spawn_blocking(move || {
            reader.wait_for_more(0, Duration::from_secs(5)).unwrap()
        })
    };
    drop(writer);
    assert_eq!(waiting.await.unwrap(), Wait::Ended);
}

/// A wait from a thread with no tokio runtime cannot be driven. It must not read a spool whose
/// writer is still going as ended.
#[test]
fn a_wait_off_the_runtime_does_not_report_the_recording_ended() {
    use ot_engine_audio::spool::{PcmError, PcmRead};

    let runtime = tokio::runtime::Runtime::new().unwrap();
    let (_tmp, spool_dir) = dir(1 << 24);
    let writer = runtime.block_on(async { spool_dir.writer(PcmFormat::S16).unwrap() });
    let reader = writer.reader();
    let got = std::thread::spawn(move || reader.wait_for_more(0, Duration::from_millis(30)))
        .join()
        .unwrap();
    assert!(
        matches!(got, Err(PcmError::NoRuntime)),
        "a writer still going read as {got:?}"
    );
    drop(writer);
}
