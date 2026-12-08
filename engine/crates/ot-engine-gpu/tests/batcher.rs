//! The per-model dynamic batcher on a manual clock. Ordering itself
//! is the `ClassQueue`'s job and is tested there; here one test checks that the batcher delegates.

use std::collections::HashMap;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use ot_engine_config::{BatchingConfig, Resolvable, check_file};
use ot_engine_core::{AudioSeconds, Class, FairnessKey};
use ot_engine_gpu::batcher::{
    Batch, BatcherConfig, BatcherConfigError, BatcherCore, Poll, Submission,
};
use ot_engine_gpu::fake::ManualClock;
use ot_engine_gpu::{ClassCap, Clock};
use proptest::prelude::*;

const MS: Duration = Duration::from_millis(1);

fn cfg(preferred: &[u32], max_batch: u32, delay: Duration, queue: usize) -> BatcherConfig {
    BatcherConfig {
        preferred_batch_sizes: preferred.to_vec(),
        max_batch,
        max_queue_delay: delay,
        max_queue_size: queue,
        live_open_max_batch: 2,
        backfill_min_share: 0.0,
    }
}

fn owner(n: u8) -> FairnessKey {
    FairnessKey([n; 16])
}

fn item<K>(class: Class, who: u8, key: K, item: u32) -> Submission<u32, K> {
    Submission {
        class,
        fairness: owner(who),
        cost: AudioSeconds(1.0),
        key,
        item,
    }
}

/// The batch, or `None` when the batcher waits or is empty.
fn ready<K>(p: Poll<u32, K>) -> Option<Batch<u32, K>> {
    match p {
        Poll::Ready(b) => Some(b),
        Poll::WaitUntil(_) | Poll::Empty | Poll::Held => None,
    }
}

fn ids<K>(b: &Batch<u32, K>) -> Vec<u32> {
    b.items.iter().map(|i| i.item).collect()
}

#[test]
fn sends_at_preferred_size_immediately() {
    let clock = ManualClock::default();
    let t0 = clock.now();
    let mut b = BatcherCore::new(cfg(&[4, 8], 8, 10 * MS, 64), ClassCap::default());
    for i in 0..3 {
        b.submit(item(Class::Bulk, 1, (), i), t0).unwrap();
    }
    assert!(matches!(b.poll(t0, false), Poll::WaitUntil(at) if at == t0 + 10 * MS));
    b.submit(item(Class::Bulk, 1, (), 3), t0).unwrap();
    assert_eq!(ids(&ready(b.poll(t0, false)).unwrap()), [0, 1, 2, 3]);
    // Nine queued: the cap (8) goes at once, the ninth waits for its delay.
    for i in 10..19 {
        b.submit(item(Class::Bulk, 1, (), i), t0).unwrap();
    }
    assert_eq!(ready(b.poll(t0, false)).unwrap().items.len(), 8);
    assert!(matches!(b.poll(t0, false), Poll::WaitUntil(_)));
}

#[test]
fn sends_partial_batch_at_max_queue_delay() {
    let clock = ManualClock::default();
    let t0 = clock.now();
    let mut b = BatcherCore::new(cfg(&[4, 8], 8, 10 * MS, 64), ClassCap::default());
    b.submit(item(Class::Bulk, 1, (), 0), t0).unwrap();
    clock.advance(4 * MS);
    b.submit(item(Class::Bulk, 1, (), 1), clock.now()).unwrap();
    clock.advance(5 * MS);
    assert!(matches!(b.poll(clock.now(), false), Poll::WaitUntil(at) if at == t0 + 10 * MS));
    clock.advance(MS);
    let batch = ready(b.poll(clock.now(), false)).unwrap();
    assert_eq!(ids(&batch), [0, 1]);
    assert_eq!(batch.items[0].queued, 10 * MS);
    assert_eq!(batch.items[1].queued, 6 * MS);
    assert!(matches!(b.poll(clock.now(), false), Poll::Empty));
}

#[test]
fn incompatible_keys_never_share_a_batch() {
    let t0 = Instant::now();
    let mut b = BatcherCore::new(cfg(&[], 8, Duration::ZERO, 64), ClassCap::default());
    for i in 0..12 {
        let key = if i % 3 == 0 { "en" } else { "de" };
        b.submit(item(Class::Bulk, u8::try_from(i % 2).unwrap(), key, i), t0)
            .unwrap();
    }
    let mut seen = Vec::new();
    while let Poll::Ready(batch) = b.poll(t0, false) {
        let want = if batch.items[0].item % 3 == 0 {
            "en"
        } else {
            "de"
        };
        assert_eq!(batch.key, want);
        for i in &batch.items {
            assert_eq!(if i.item % 3 == 0 { "en" } else { "de" }, batch.key);
        }
        seen.extend(ids(&batch));
    }
    seen.sort_unstable();
    assert_eq!(seen, (0..12).collect::<Vec<_>>());
}

#[test]
fn full_queue_rejects_with_retry_after() {
    let t0 = Instant::now();
    let mut b = BatcherCore::new(cfg(&[], 4, 2 * MS, 2), ClassCap::default());
    b.submit(item(Class::Bulk, 1, (), 0), t0).unwrap();
    b.submit(item(Class::Bulk, 1, (), 1), t0).unwrap();
    let busy = b.submit(item(Class::Bulk, 1, (), 2), t0).unwrap_err();
    assert_eq!(busy.item, 2);
    assert_eq!(busy.retry_after, 2 * MS);
    b.record_exec(50 * MS);
    let busy = b.submit(item(Class::Bulk, 1, (), 3), t0).unwrap_err();
    assert_eq!(busy.retry_after, 50 * MS);
    // The bound is per class, as in the job queue.
    b.submit(item(Class::Interactive, 1, (), 4), t0).unwrap();
}

#[test]
fn class_cap_follows_refused_lease() {
    let t0 = Instant::now();
    let cap = ClassCap::default();
    let mut b = BatcherCore::new(cfg(&[8], 8, 10 * MS, 64), cap.clone());
    for i in 0..8 {
        b.submit(item(Class::Bulk, 1, (), i), t0).unwrap();
    }
    // The registry was refused a workspace for 8 items: the cap halves to 4.
    assert_eq!(cap.shrink_below(8), 4);
    assert_eq!(b.cap(false), 4);
    assert_eq!(ids(&ready(b.poll(t0, false)).unwrap()), [0, 1, 2, 3]);
    assert_eq!(ids(&ready(b.poll(t0, false)).unwrap()), [4, 5, 6, 7]);
}

#[test]
fn a_class_the_executor_has_no_room_for_keeps_its_place() {
    let t0 = Instant::now();
    let batch_room = Arc::new(AtomicBool::new(false));
    let room = Arc::clone(&batch_room);
    let mut b = BatcherCore::new(cfg(&[], 1, Duration::ZERO, 64), ClassCap::default())
        .admitting(move |c| c == Class::Live || room.load(Ordering::SeqCst));
    for i in 0..2 {
        b.submit(item(Class::Bulk, 1, (), i), t0).unwrap();
    }
    assert!(matches!(b.poll(t0, false), Poll::Held));
    b.submit(item(Class::Live, 2, (), 9), t0).unwrap();
    assert_eq!(ids(&ready(b.poll(t0, false)).unwrap()), [9]);
    assert!(matches!(b.poll(t0, false), Poll::Held));
    batch_room.store(true, Ordering::SeqCst);
    assert_eq!(
        ids(&ready(b.poll(t0, false)).unwrap()),
        [0],
        "bulk kept its order"
    );
    assert_eq!(ids(&ready(b.poll(t0, false)).unwrap()), [1]);
}

#[test]
fn live_open_caps_the_batch_class() {
    let t0 = Instant::now();
    let mut b = BatcherCore::new(cfg(&[], 8, Duration::ZERO, 64), ClassCap::default());
    for i in 0..5 {
        b.submit(item(Class::Bulk, 1, (), i), t0).unwrap();
    }
    assert_eq!(ready(b.poll(t0, true)).unwrap().items.len(), 2);
    assert_eq!(ready(b.poll(t0, false)).unwrap().items.len(), 3);
}

#[test]
fn batch_order_is_the_class_queue_order() {
    let t0 = Instant::now();
    let mut b = BatcherCore::new(cfg(&[], 1, Duration::ZERO, 64), ClassCap::default());
    b.submit(item(Class::Bulk, 9, (), 100), t0).unwrap();
    b.submit(item(Class::Interactive, 9, (), 200), t0).unwrap();
    // Owner 1 queues ten items, then owner 2 queues one: round-robin interleaves owner 2.
    for i in 0..10 {
        b.submit(item(Class::Backfill, 1, (), i), t0).unwrap();
    }
    b.submit(item(Class::Backfill, 2, (), 50), t0).unwrap();
    let mut order = Vec::new();
    while let Poll::Ready(batch) = b.poll(t0, false) {
        order.extend(ids(&batch));
    }
    assert_eq!(order[..4], [200, 100, 0, 50]);
    assert_eq!(order[4..], [1, 2, 3, 4, 5, 6, 7, 8, 9]);
}

#[test]
fn cancelled_items_leave_the_queue_and_their_group() {
    let t0 = Instant::now();
    let mut b = BatcherCore::new(cfg(&[4], 8, 10 * MS, 64), ClassCap::default());
    for i in 0..4 {
        b.submit(item(Class::Bulk, 1, (), i), t0).unwrap();
    }
    let mut gone = b.cancel_where(|i| i % 2 == 0);
    gone.sort_unstable();
    assert_eq!(gone, [0, 2]);
    // Two left: no preferred batch, so it waits for the delay instead of sending 4.
    assert!(matches!(b.poll(t0, false), Poll::WaitUntil(_)));
    assert_eq!(ids(&ready(b.poll(t0 + 10 * MS, false)).unwrap()), [1, 3]);
}

#[test]
fn every_shipped_profile_batching_validates_against_batcher_config() {
    let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../config");
    let mut checked = 0;
    let mut files: Vec<_> = std::fs::read_dir(dir.join("profiles"))
        .unwrap()
        .map(|e| e.unwrap().path())
        .collect();
    files.push(dir.join("operator.sweep.toml"));
    for path in files {
        let loaded = check_file(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
        let m = &loaded.config.models;
        let share = loaded.config.admission.backfill_min_share;
        for (id, b) in [
            ("whisper-large-v3-turbo", &m.whisper_large_v3_turbo.batching),
            ("parakeet-tdt-0_6b-v3", &m.parakeet_tdt_0_6b_v3.batching),
        ] {
            match BatcherConfig::from_config(id, b, share) {
                Ok(_) => checked += 1,
                // Only a pending row may stop it; a resolved table must be a valid batcher.
                Err(BatcherConfigError::Pending { .. }) => {}
                Err(e) => panic!("{}: {e}", path.display()),
            }
        }
    }
    // The sweep file resolves both tables.
    assert!(checked >= 2, "{checked}");
    // The built-in defaults alone leave the batching rows pending (every shipped profile,
    // the cpu one included, now resolves them): the error names the row.
    let defaults = ot_engine_config::built_in().unwrap();
    let err = BatcherConfig::from_config(
        "whisper-large-v3-turbo",
        &defaults.models.whisper_large_v3_turbo.batching,
        0.05,
    )
    .unwrap_err();
    assert!(err.to_string().contains("S14"), "{err}");
}

#[test]
fn an_invalid_table_is_refused_with_its_key() {
    let b = BatchingConfig {
        preferred_batch_sizes: Resolvable::Value(vec![8, 4]),
        max_batch: Resolvable::Value(8),
        max_queue_delay_us: Resolvable::Value(100),
        max_queue_size: 16,
        live_open_max_batch: 1,
    };
    let err = BatcherConfig::from_config("m", &b, 0.0)
        .unwrap_err()
        .to_string();
    assert!(
        err.contains("models.m.batching.preferred_batch_sizes"),
        "{err}"
    );
}

#[derive(Debug, Clone)]
enum Op {
    Submit(u8),
    Advance(u8),
    Poll,
    Cancel(u8),
}

fn op() -> impl Strategy<Value = Op> {
    prop_oneof![
        4 => (0u8..4).prop_map(Op::Submit),
        1 => (0u8..20).prop_map(Op::Advance),
        3 => Just(Op::Poll),
        1 => (0u8..4).prop_map(Op::Cancel),
    ]
}

const CLASSES: [Class; 4] = [
    Class::Live,
    Class::Interactive,
    Class::Bulk,
    Class::Backfill,
];

proptest! {
    /// No item is lost or duplicated, every batch is within the cap and of one key, and a
    /// job's dispatched items come out in index order (its windows share class, owner and key).
    #[test]
    fn items_are_neither_lost_nor_duplicated(ops in proptest::collection::vec(op(), 1..200)) {
        let clock = ManualClock::default();
        let mut b = BatcherCore::new(cfg(&[2, 4], 4, 5 * MS, 8), ClassCap::default());
        let mut next: HashMap<u8, u32> = HashMap::new();
        let mut accepted = Vec::new();
        let mut out = Vec::new();
        for op in ops {
            match op {
                Op::Submit(job) => {
                    // A job keeps one class and one key, so its order is defined.
                    let idx = next.entry(job).or_default();
                    let id = u32::from(job) * 1000 + *idx;
                    let s = Submission {
                        class: CLASSES[usize::from(job % 4)],
                        fairness: owner(job),
                        cost: AudioSeconds(1.0),
                        key: job % 2,
                        item: id,
                    };
                    if b.submit(s, clock.now()).is_ok() {
                        accepted.push(id);
                        *idx += 1;
                    }
                }
                Op::Advance(ms) => clock.advance(MS * u32::from(ms)),
                Op::Poll => {
                    if let Poll::Ready(batch) = b.poll(clock.now(), false) {
                        prop_assert!(!batch.items.is_empty() && batch.items.len() <= 4);
                        for i in &batch.items {
                            prop_assert_eq!(u8::try_from(i.item / 1000).unwrap() % 2, batch.key);
                        }
                        out.extend(ids(&batch));
                    }
                }
                Op::Cancel(job) => {
                    let gone = b.cancel_where(|i| i / 1000 == u32::from(job));
                    accepted.retain(|i| !gone.contains(i));
                }
            }
        }
        while let Some(batch) = b.flush(clock.now(), false) {
            out.extend(ids(&batch));
        }
        prop_assert!(b.is_empty());
        let mut sorted_out = out.clone();
        sorted_out.sort_unstable();
        let mut sorted_in = accepted.clone();
        sorted_in.sort_unstable();
        prop_assert_eq!(sorted_out, sorted_in);
        for job in 0..4u32 {
            let seq: Vec<u32> = out.iter().copied().filter(|i| i / 1000 == job).collect();
            prop_assert!(seq.windows(2).all(|w| w[0] < w[1]), "job {} out of order: {:?}", job, seq);
        }
    }
}
