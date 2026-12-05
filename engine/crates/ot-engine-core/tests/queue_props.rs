//! `ClassQueue`: capacity, class priority, fairness, FIFO, backfill share, no starvation.

use std::collections::HashMap;
use std::time::Duration;

use ot_engine_core::{AudioSeconds, Class, ClassQueue, FairnessKey, QueueConfig};
use proptest::prelude::*;

fn key(n: u8) -> FairnessKey {
    FairnessKey([n; 16])
}

fn q(max: usize, share: f64) -> ClassQueue<u32> {
    ClassQueue::new(&QueueConfig::new(max, share))
}

fn drain(queue: &ClassQueue<u32>) -> Vec<u32> {
    std::iter::from_fn(|| queue.try_pop_where(|_| true).map(|q| q.item)).collect()
}

#[test]
fn queue_rejects_at_capacity() {
    let queue = q(3, 0.0);
    for i in 0..3 {
        queue
            .try_push(Class::Bulk, key(0), AudioSeconds(1.0), i)
            .unwrap();
    }
    let full = queue
        .try_push(Class::Bulk, key(0), AudioSeconds(1.0), 99)
        .unwrap_err();
    assert_eq!(full.class, Class::Bulk);
    assert_eq!(full.item, 99, "the refused item comes back to the caller");
    assert_eq!(queue.depth(Class::Bulk), 3);
    // The bound is per class: another class still has room.
    queue
        .try_push(Class::Interactive, key(0), AudioSeconds(1.0), 7)
        .unwrap();
}

#[test]
fn class_priority_is_strict() {
    let queue = q(16, 0.0);
    queue
        .try_push(Class::Backfill, key(0), AudioSeconds(1.0), 4)
        .unwrap();
    queue
        .try_push(Class::Bulk, key(0), AudioSeconds(1.0), 3)
        .unwrap();
    queue
        .try_push(Class::Interactive, key(0), AudioSeconds(1.0), 2)
        .unwrap();
    queue
        .try_push(Class::Live, key(0), AudioSeconds(1.0), 1)
        .unwrap();
    queue
        .try_push(Class::Bulk, key(1), AudioSeconds(1.0), 33)
        .unwrap();
    assert_eq!(drain(&queue), vec![1, 2, 3, 33, 4]);
}

#[test]
fn fairness_round_robins_keys() {
    let queue = q(64, 0.0);
    for i in 0..10 {
        queue
            .try_push(Class::Bulk, key(1), AudioSeconds(1.0), 100 + i)
            .unwrap();
    }
    queue
        .try_push(Class::Bulk, key(2), AudioSeconds(1.0), 200)
        .unwrap();
    let order = drain(&queue);
    assert_eq!(
        &order[..3],
        &[100, 200, 101],
        "the short key is served second"
    );
    assert_eq!(order.len(), 11);
}

#[test]
fn three_keys_alternate_until_each_is_empty() {
    let queue = q(64, 0.0);
    for (k, n) in [(1u8, 3u32), (2, 1), (3, 2)] {
        for i in 0..n {
            queue
                .try_push(
                    Class::Interactive,
                    key(k),
                    AudioSeconds(1.0),
                    u32::from(k) * 10 + i,
                )
                .unwrap();
        }
    }
    assert_eq!(drain(&queue), vec![10, 20, 30, 11, 31, 12]);
}

#[test]
fn fifo_inside_a_key() {
    let queue = q(64, 0.0);
    for i in 0..20 {
        queue
            .try_push(Class::Bulk, key(5), AudioSeconds(1.0), i)
            .unwrap();
    }
    assert_eq!(drain(&queue), (0..20).collect::<Vec<_>>());
}

#[test]
fn try_pop_where_takes_the_first_fitting_head_and_keeps_the_rest_in_order() {
    let queue = q(64, 0.0);
    queue
        .try_push(Class::Bulk, key(1), AudioSeconds(1.0), 1)
        .unwrap();
    queue
        .try_push(Class::Bulk, key(1), AudioSeconds(1.0), 2)
        .unwrap();
    queue
        .try_push(Class::Bulk, key(2), AudioSeconds(1.0), 3)
        .unwrap();
    // 2 is not a head (FIFO inside key 1), so the even predicate takes nothing from key 1.
    assert_eq!(
        queue.try_pop_where(|q| q.item % 2 == 0).map(|q| q.item),
        None
    );
    assert_eq!(
        queue.try_pop_where(|q| q.item == 3).map(|q| q.item),
        Some(3)
    );
    assert_eq!(drain(&queue), vec![1, 2]);
}

#[test]
fn remove_where_takes_an_item_from_the_middle() {
    let queue = q(64, 0.0);
    for i in 0..5 {
        queue
            .try_push(Class::Bulk, key(1), AudioSeconds(1.0), i)
            .unwrap();
    }
    assert_eq!(queue.remove_where(|q| q.item == 2).map(|q| q.item), Some(2));
    assert_eq!(queue.depth(Class::Bulk), 4);
    assert_eq!(drain(&queue), vec![0, 1, 3, 4]);
}

#[tokio::test(start_paused = true)]
async fn pop_waits_for_a_push_and_is_cancel_safe() {
    let queue = std::sync::Arc::new(q(8, 0.0));
    // A pop that times out must not take an item.
    assert!(
        tokio::time::timeout(Duration::from_millis(10), queue.pop())
            .await
            .is_err()
    );
    let popper = tokio::spawn({
        let queue = std::sync::Arc::clone(&queue);
        async move { queue.pop().await.item }
    });
    tokio::task::yield_now().await;
    queue
        .try_push(Class::Bulk, key(0), AudioSeconds(1.0), 42)
        .unwrap();
    assert_eq!(popper.await.unwrap(), 42);
    assert!(queue.is_empty());
}

const WINDOW: usize = 200;

proptest! {
    /// Under saturating Bulk and Backfill work, backfill's share of served audio-seconds over
    /// every full window of 200 pops is at least `min_share - 1/200` (every item has the
    /// same cost, so one pop is 1/200 of a window).
    #[test]
    fn backfill_share_holds(
        min_share in 0.01f64..0.5,
        cost in 0.5f64..100.0,
        arrivals in proptest::collection::vec(any::<bool>(), 600..1200),
    ) {
        let queue = q(4096, min_share);
        let mut next = 0u32;
        let mut push = |queue: &ClassQueue<u32>, class: Class| {
            queue.try_push(class, key(0), AudioSeconds(cost), next).unwrap();
            next += 1;
        };
        for _ in 0..8 {
            push(&queue, Class::Bulk);
            push(&queue, Class::Backfill);
        }
        let mut served = Vec::new();
        for bulk_arrives in arrivals {
            push(&queue, if bulk_arrives { Class::Bulk } else { Class::Backfill });
            // Keep both classes saturated.
            if queue.depth(Class::Bulk) == 0 { push(&queue, Class::Bulk); }
            if queue.depth(Class::Backfill) == 0 { push(&queue, Class::Backfill); }
            served.push(queue.try_pop_where(|_| true).unwrap().class);
        }
        let floor = min_share - 1.0 / WINDOW as f64;
        for w in served.windows(WINDOW) {
            let backfill = w.iter().filter(|c| **c == Class::Backfill).count();
            let share = backfill as f64 / WINDOW as f64;
            prop_assert!(share >= floor - 1e-9, "share {share} below {floor}");
        }
    }

    /// With everything pushed up front, each item is popped within a bound that depends only
    /// on what was ahead of it: every item of a higher class, every backfill item (the share
    /// may pull them forward), and per other key of its class at most as many items as its
    /// own depth inside its key.
    #[test]
    fn no_key_starves(
        items in proptest::collection::vec((0usize..4, 0u8..4), 1..300),
        share in 0.0f64..0.3,
    ) {
        let queue = q(4096, share);
        let mut meta = Vec::new();
        let mut per_key: HashMap<(usize, u8), u32> = HashMap::new();
        for (i, (c, k)) in items.iter().enumerate() {
            let class = Class::ALL[*c];
            let depth = per_key.entry((*c, *k)).or_insert(0);
            *depth += 1;
            meta.push((class, *k, *depth));
            queue.try_push(class, key(*k), AudioSeconds(1.0), u32::try_from(i).unwrap()).unwrap();
        }
        let order = drain(&queue);
        prop_assert_eq!(order.len(), items.len());
        let backfill_total = meta.iter().filter(|m| m.0 == Class::Backfill).count();
        for (pos, id) in order.iter().enumerate() {
            let (class, k, depth) = meta[*id as usize];
            let higher = meta.iter().filter(|m| m.0 < class).count();
            let same_class_others: usize = per_key
                .iter()
                .filter(|((c, kk), _)| Class::ALL[*c] == class && *kk != k)
                .map(|(_, n)| (*n).min(depth) as usize)
                .sum();
            let bound = higher + backfill_total + same_class_others + depth as usize;
            prop_assert!(pos < bound, "item {id} popped at {pos}, bound {bound}");
        }
    }
}
