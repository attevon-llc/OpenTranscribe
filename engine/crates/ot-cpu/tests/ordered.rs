//! `Compute::produce_in_order`: items are made on the pool but consumed on the calling thread in
//! index order, an error from `consume` stops the consuming, and a panic in one item surfaces.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::thread;
use std::time::Duration;

use ot_cpu::{Compute, CpuError};

#[test]
fn results_are_consumed_in_submission_order_when_early_items_finish_last() -> Result<(), CpuError> {
    let compute = Compute::new(4)?;
    let n = 24;
    let mut seen = Vec::new();
    let outcome: Result<(), ()> = compute.produce_in_order(
        n,
        |i| {
            // Early items sleep longest, so completion order is the reverse of submission order.
            thread::sleep(Duration::from_millis(((n - i) as u64) * 2));
            i
        },
        |i| {
            seen.push(i);
            Ok(())
        },
    );
    assert_eq!(outcome, Ok(()));
    assert_eq!(seen, (0..n).collect::<Vec<_>>());
    Ok(())
}

#[test]
fn consume_runs_on_the_calling_thread_and_a_single_thread_pool_does_not_deadlock()
-> Result<(), CpuError> {
    let compute = Compute::new(1)?;
    let caller = thread::current().id();
    let mut count = 0;
    let outcome: Result<(), ()> = compute.produce_in_order(
        8,
        |i| i * 2,
        |v| {
            assert_eq!(thread::current().id(), caller);
            assert_eq!(v, count * 2);
            count += 1;
            Ok(())
        },
    );
    assert_eq!(outcome, Ok(()));
    assert_eq!(count, 8);
    Ok(())
}

#[test]
fn zero_and_one_item_are_handled_without_the_pool() -> Result<(), CpuError> {
    let compute = Compute::new(2)?;
    let mut seen = Vec::new();
    let none: Result<(), ()> = compute.produce_in_order(
        0,
        |i| i,
        |i| {
            seen.push(i);
            Ok(())
        },
    );
    assert_eq!((none, seen.len()), (Ok(()), 0));
    let one: Result<(), ()> = compute.produce_in_order(
        1,
        |i| i + 7,
        |i| {
            seen.push(i);
            Ok(())
        },
    );
    assert_eq!((one, seen), (Ok(()), vec![7]));
    Ok(())
}

#[test]
fn the_first_consume_error_is_returned_and_later_items_are_not_consumed() -> Result<(), CpuError> {
    let compute = Compute::new(3)?;
    let consumed = AtomicUsize::new(0);
    let outcome = compute.produce_in_order(
        10,
        |i| i,
        |i| {
            consumed.fetch_add(1, Ordering::SeqCst);
            if i == 3 {
                Err(format!("stop at {i}"))
            } else {
                Ok(())
            }
        },
    );
    assert_eq!(outcome, Err("stop at 3".to_owned()));
    assert_eq!(consumed.load(Ordering::SeqCst), 4);
    Ok(())
}

#[test]
fn a_panic_in_one_block_surfaces_to_the_caller() -> Result<(), CpuError> {
    let compute = Compute::new(3)?;
    let result = catch_unwind(AssertUnwindSafe(|| {
        let _: Result<(), ()> = compute.produce_in_order(
            6,
            |i| {
                assert_ne!(i, 4, "block 4 fails");
                i
            },
            |_| Ok(()),
        );
    }));
    assert!(
        result.is_err(),
        "the panic of block 4 must reach the caller"
    );
    // The pool is still usable afterwards.
    let mut total = 0;
    let after: Result<(), ()> = compute.produce_in_order(
        4,
        |i| i,
        |i| {
            total += i;
            Ok(())
        },
    );
    assert_eq!((after, total), (Ok(()), 6));
    Ok(())
}
