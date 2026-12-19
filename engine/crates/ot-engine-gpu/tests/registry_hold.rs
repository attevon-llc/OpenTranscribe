//! How long an idle model holds its memory against a request that needs it. The real-app run on
//! the RTX 3080 Ti (2026-12-08/09, `rtx3080ti-12g`, `registry.min_residency_s = 120`) found:
//!
//! - every model switch that needed room waited `admission.load_wait_s` (30 s) plus a tick for
//!   idle models that had finished their work (tiny behind a distil-large-v3 idle for 52 s, which
//!   loads in 2 s);
//! - live Nemotron waited the full 30 s at session start (its audio lost) while idle Parakeet,
//!   turbo and the embedder held the card.
//!
//! The policy now: an idle model is held for twice its own measured load time (at most
//! `registry.min_residency_s`), the cost of loading it again if it is asked for next, so two
//! alternating models still do not thrash; a waiter of a higher class does not wait for a hold at
//! all; work in flight always holds a model.

#[expect(dead_code, reason = "helpers of the registry tests")]
mod common;

use std::cell::RefCell;
use std::io::Write;
use std::sync::Once;

use common::{SECOND, World};
use ot_engine_core::Class;
use ot_engine_gpu::{Clock, ModelId, ModelState, RegistryError, Residency};

/// REALAPP 23:26:00: tiny waited 33 s while distil-large-v3 (a 2 s load) sat idle for 52 s.
#[test]
fn an_idle_model_past_twice_its_load_time_gives_way_at_once() {
    let w = World::new(&[]).unwrap_or_else(|e| unreachable!("{e}"));
    w.model("speakrs", Residency::Pinned, 4_200, 1);
    w.model("distil", Residency::Lazy, 3_200, 2);
    w.model("medium", Residency::Lazy, 2_300, 4);
    w.model("tiny", Residency::Lazy, 800, 1);
    w.reg.load_pinned().unwrap_or_else(|e| unreachable!("{e}"));
    w.load("distil").unwrap_or_else(|e| unreachable!("{e}"));
    w.clock.advance(47 * SECOND);
    w.load("medium").unwrap_or_else(|e| unreachable!("{e}"));
    w.clock.advance(5 * SECOND);
    // 9 700 of 10 000 MiB leased; tiny needs 800.
    w.reg
        .acquire(&ModelId::new("tiny"), w.clock.now())
        .map(drop)
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(w.state("distil"), Some(ModelState::Absent));
    assert_eq!(
        w.state("medium"),
        Some(ModelState::Ready),
        "inside its 8 s hold, and not needed"
    );
}

/// Two models that cannot share the card and are asked for in turn: the one just used holds for
/// twice its load time, so the other waits at most what reloading it would cost.
#[test]
fn a_model_just_used_holds_for_twice_its_load_time_then_gives_way() {
    let w = World::new(&[]).unwrap_or_else(|e| unreachable!("{e}"));
    w.model("a", Residency::Lazy, 6_000, 10);
    w.model("b", Residency::Lazy, 6_000, 1);
    w.load("a").unwrap_or_else(|e| unreachable!("{e}"));
    let since = w.clock.now();
    match w.reg.acquire(&ModelId::new("b"), since) {
        Err(RegistryError::Wait { retry_after, .. }) => assert_eq!(retry_after, 20 * SECOND),
        other => panic!("expected Wait, got {other:?}"),
    }
    w.clock.advance(20 * SECOND);
    w.reg
        .acquire(&ModelId::new("b"), since)
        .map(drop)
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(w.state("a"), Some(ModelState::Absent));
}

/// REALAPP 23:34:48: a live session's streaming model takes idle batch models' room at once;
/// batch work in flight still holds its model.
#[test]
fn a_live_load_evicts_idle_models_at_once_but_never_busy_ones() {
    let w = World::new(&[]).unwrap_or_else(|e| unreachable!("{e}"));
    w.model_as("speakrs", Class::Bulk, Residency::Pinned, (4_200, 1));
    w.model_as("parakeet", Class::Bulk, Residency::Lazy, (1_800, 60));
    w.model_as("turbo", Class::Interactive, Residency::Lazy, (3_000, 60));
    w.model_as("nemotron", Class::Live, Residency::Lazy, (2_400, 5));
    w.reg.load_pinned().unwrap_or_else(|e| unreachable!("{e}"));
    w.load("parakeet").unwrap_or_else(|e| unreachable!("{e}"));
    w.load("turbo").unwrap_or_else(|e| unreachable!("{e}"));
    let _batch = w
        .reg
        .work(&ModelId::new("parakeet"))
        .unwrap_or_else(|e| unreachable!("{e}"));
    // 9 000 of 10 000 MiB leased; Nemotron needs 2 400: only idle turbo can make room.
    w.reg
        .acquire(&ModelId::new("nemotron"), w.clock.now())
        .map(drop)
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(w.state("turbo"), Some(ModelState::Absent));
    assert_eq!(
        w.state("parakeet"),
        Some(ModelState::Ready),
        "work in flight"
    );
}

thread_local! {
    /// What this thread's events wrote; each test reads only its own thread's lines.
    static CAPTURED: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
}

struct ThreadSink;

impl Write for ThreadSink {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        CAPTURED.with(|c| c.borrow_mut().extend_from_slice(buf));
        Ok(buf.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

/// Installs the one process-wide subscriber, once. A per-test `with_default` is not enough:
/// tracing caches each callsite's interest, and a callsite first hit by a parallel test with no
/// subscriber can be cached as "never", so this test's scoped subscriber missed events at random
/// (https://docs.rs/tracing/0.1.44/tracing/callsite/index.html). A global subscriber keeps every
/// callsite enabled; the thread-local sink keeps each test's output its own.
fn capture_logs() {
    static INSTALL: Once = Once::new();
    INSTALL.call_once(|| {
        let subscriber = tracing_subscriber::fmt()
            .with_writer(|| ThreadSink)
            .with_ansi(false)
            .finish();
        tracing::subscriber::set_global_default(subscriber).unwrap_or_else(|e| unreachable!("{e}"));
    });
    CAPTURED.with(|c| c.borrow_mut().clear());
}

/// REALAPP 23:34:48-23:35:17: a request asked again on every piece of audio logged 1442 waits
/// in 30 s. The registry logs a model's wait once, then one summary when the wait ends.
#[test]
fn a_waiting_load_is_logged_once_then_summarised() {
    capture_logs();
    {
        let w = World::new(&[]).unwrap_or_else(|e| unreachable!("{e}"));
        w.model("a", Residency::Lazy, 6_000, 1);
        w.model("b", Residency::Lazy, 6_000, 1);
        w.load("a").unwrap_or_else(|e| unreachable!("{e}"));
        let busy = w
            .reg
            .work(&ModelId::new("a"))
            .unwrap_or_else(|e| unreachable!("{e}"));
        let since = w.clock.now();
        for _ in 0..48 {
            assert!(matches!(
                w.reg.acquire(&ModelId::new("b"), since),
                Err(RegistryError::Wait { .. })
            ));
        }
        drop(busy);
        w.clock.advance(3 * SECOND);
        w.reg
            .acquire(&ModelId::new("b"), since)
            .map(drop)
            .unwrap_or_else(|e| unreachable!("{e}"));
    }
    let text = CAPTURED.with(|c| String::from_utf8_lossy(&c.borrow()).into_owned());
    let count = |needle: &str| text.lines().filter(|l| l.contains(needle)).count();
    assert_eq!(count("a model is waiting for device memory"), 1, "{text}");
    assert_eq!(count("a model waited for device memory"), 1, "{text}");
    assert!(text.contains("refusals=48"), "{text}");
}
