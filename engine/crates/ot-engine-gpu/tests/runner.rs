//! The model runner thread: dispatch, the live gate, panics and graceful shutdown (wave-2 plan
//! section 5.3). Real threads on the system clock, with short bounded waits.

use std::sync::Arc;
use std::sync::mpsc::{self, Receiver, SyncSender};
use std::time::Duration;

use ot_engine_core::{AudioSeconds, Class, FairnessKey};
use ot_engine_gpu::batcher::{Batch, BatcherConfig, BatcherCore, Submission};
use ot_engine_gpu::runner::{Continuous, Gate, ModelRunner, RunnerError, SubmitError};
use ot_engine_gpu::{ClassCap, ModelId, SystemClock};

const WAIT: Duration = Duration::from_secs(5);
const HOUR: Duration = Duration::from_secs(3_600);

fn core(max_batch: u32, delay: Duration, queue: usize) -> BatcherCore<u32, ()> {
    BatcherCore::new(
        BatcherConfig {
            preferred_batch_sizes: Vec::new(),
            max_batch,
            max_queue_delay: delay,
            max_queue_size: queue,
            live_open_max_batch: 2,
            backfill_min_share: 0.0,
        },
        ClassCap::default(),
    )
}

fn item(i: u32) -> Submission<u32, ()> {
    Submission {
        class: Class::Bulk,
        fairness: FairnessKey([1; 16]),
        cost: AudioSeconds(1.0),
        key: (),
        item: i,
    }
}

type Seen = (Vec<u32>, Option<String>);

/// A runner whose executor reports each batch's items and thread name.
fn recording(
    core: BatcherCore<u32, ()>,
    gate: Arc<Gate>,
) -> std::io::Result<(ModelRunner<u32, ()>, Receiver<Seen>)> {
    let (tx, rx): (SyncSender<Seen>, _) = mpsc::sync_channel(64);
    let runner = ModelRunner::spawn(
        ModelId::new("m"),
        core,
        gate,
        Arc::new(SystemClock),
        move |b: Batch<u32, ()>| {
            let ids = b.items.into_iter().map(|i| i.item).collect();
            let name = std::thread::current().name().map(str::to_owned);
            let _ = tx.send((ids, name));
        },
    )?;
    Ok((runner, rx))
}

fn collect(rx: &Receiver<Seen>, n: usize) -> Vec<Seen> {
    let mut out = Vec::new();
    while out.iter().map(|(ids, _): &Seen| ids.len()).sum::<usize>() < n {
        match rx.recv_timeout(WAIT) {
            Ok(seen) => out.push(seen),
            Err(_) => break,
        }
    }
    out
}

#[test]
fn runs_batches_on_its_own_thread() {
    let (runner, rx) = recording(core(4, Duration::ZERO, 64), Arc::default()).unwrap();
    let h = runner.handle();
    for i in 0..10 {
        h.submit(item(i)).unwrap();
    }
    let seen = collect(&rx, 10);
    let mut all: Vec<u32> = seen.iter().flat_map(|(ids, _)| ids.clone()).collect();
    all.sort_unstable();
    assert_eq!(all, (0..10).collect::<Vec<_>>());
    for (ids, name) in &seen {
        assert!(!ids.is_empty() && ids.len() <= 4, "{ids:?}");
        assert_eq!(name.as_deref(), Some("ot-model-m"));
    }
    runner.shutdown(WAIT).unwrap();
}

#[test]
fn shutdown_drains_queued_items_then_refuses_new_ones() {
    // An hour's delay: nothing would leave before shutdown.
    let (runner, rx) = recording(core(8, HOUR, 64), Arc::default()).unwrap();
    let h = runner.handle();
    for i in 0..3 {
        h.submit(item(i)).unwrap();
    }
    assert!(rx.recv_timeout(Duration::from_millis(50)).is_err());
    runner.shutdown(WAIT).unwrap();
    let (ids, _) = rx.recv_timeout(WAIT).unwrap();
    assert_eq!(ids, [0, 1, 2]);
    match h.submit(item(9)) {
        Err(SubmitError::Closed(9)) => {}
        other => panic!("expected Closed, got {other:?}"),
    }
}

#[test]
fn a_full_class_is_busy_without_blocking() {
    let (runner, _rx) = recording(core(8, HOUR, 1), Arc::default()).unwrap();
    let h = runner.handle();
    h.submit(item(0)).unwrap();
    match h.submit(item(1)) {
        Err(SubmitError::Busy(busy)) => assert_eq!(busy.item, 1),
        other => panic!("expected Busy, got {other:?}"),
    }
    assert_eq!(h.queued(), 1);
    assert_eq!(h.cancel_where(|i| *i == 0), [0]);
    runner.shutdown(WAIT).unwrap();
}

#[test]
fn shutdown_times_out_while_a_batch_runs() {
    let (started_tx, started) = mpsc::sync_channel(1);
    let (release, release_rx) = mpsc::sync_channel::<()>(1);
    let runner = ModelRunner::spawn(
        ModelId::new("slow"),
        core(1, Duration::ZERO, 8),
        Arc::default(),
        Arc::new(SystemClock),
        move |_b: Batch<u32, ()>| {
            let _ = started_tx.send(());
            let _ = release_rx.recv_timeout(WAIT);
        },
    )
    .unwrap();
    runner.handle().submit(item(0)).unwrap();
    started.recv_timeout(WAIT).unwrap();
    match runner.shutdown(Duration::from_millis(50)) {
        Err(RunnerError::ShutdownTimeout { model, .. }) => assert_eq!(model.as_str(), "slow"),
        other => panic!("expected ShutdownTimeout, got {other:?}"),
    }
    release.send(()).unwrap();
}

#[test]
fn a_panicking_executor_does_not_stop_the_runner() {
    let (tx, rx) = mpsc::sync_channel(8);
    let runner = ModelRunner::spawn(
        ModelId::new("m"),
        core(1, Duration::ZERO, 8),
        Arc::default(),
        Arc::new(SystemClock),
        move |b: Batch<u32, ()>| {
            let id = b.items[0].item;
            assert!(id != 0, "planted executor failure");
            let _ = tx.send(id);
        },
    )
    .unwrap();
    let h = runner.handle();
    h.submit(item(0)).unwrap();
    h.submit(item(1)).unwrap();
    assert_eq!(rx.recv_timeout(WAIT).unwrap(), 1);
    runner.shutdown(WAIT).unwrap();
}

#[test]
fn the_live_gate_caps_batches() {
    let gate = Arc::new(Gate::default());
    gate.set_live_open(true);
    let (runner, rx) = recording(core(8, HOUR, 64), Arc::clone(&gate)).unwrap();
    let h = runner.handle();
    for i in 0..8 {
        h.submit(item(i)).unwrap();
    }
    let seen = collect(&rx, 8);
    assert_eq!(seen.iter().map(|(ids, _)| ids.len()).sum::<usize>(), 8);
    assert!(seen.iter().all(|(ids, _)| ids.len() <= 2), "{seen:?}");
    runner.shutdown(WAIT).unwrap();
}

/// What a fake lane reports.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Event {
    Admit(Vec<u32>),
    Done(u32),
}

/// A fake decode lane of `slots` rows: item `i` needs `i` steps, a finished item frees its row.
struct Lane {
    slots: u32,
    running: Vec<(u32, u32)>,
    tx: SyncSender<Event>,
}

impl Continuous<u32, ()> for Lane {
    fn room(&self) -> u32 {
        self.slots
            .saturating_sub(u32::try_from(self.running.len()).unwrap_or(u32::MAX))
    }

    fn admit(&mut self, batch: Batch<u32, ()>) {
        let ids: Vec<u32> = batch.items.iter().map(|i| i.item).collect();
        assert!(
            ids.len() as u32 <= self.room(),
            "a batch larger than the room"
        );
        let _ = self.tx.send(Event::Admit(ids.clone()));
        self.running.extend(ids.into_iter().map(|i| (i, i)));
    }

    fn step(&mut self) -> bool {
        for r in &mut self.running {
            r.1 = r.1.saturating_sub(1);
        }
        for (id, _) in self.running.iter().filter(|r| r.1 == 0) {
            let _ = self.tx.send(Event::Done(*id));
        }
        self.running.retain(|r| r.1 > 0);
        std::thread::sleep(Duration::from_millis(2));
        !self.running.is_empty()
    }
}

fn continuous(slots: u32) -> std::io::Result<(ModelRunner<u32, ()>, Receiver<Event>)> {
    let (tx, rx) = mpsc::sync_channel(256);
    let runner = ModelRunner::spawn_continuous(
        ModelId::new("lane"),
        core(8, Duration::ZERO, 64),
        Arc::default(),
        Arc::new(SystemClock),
        move |driver| {
            let mut lane = Lane {
                slots,
                running: Vec::new(),
                tx,
            };
            driver.drive(&mut lane);
        },
    )?;
    Ok((runner, rx))
}

fn events(rx: &Receiver<Event>, done: usize) -> Vec<Event> {
    let mut out = Vec::new();
    while out.iter().filter(|e| matches!(e, Event::Done(_))).count() < done {
        match rx.recv_timeout(WAIT) {
            Ok(e) => out.push(e),
            Err(_) => break,
        }
    }
    out
}

#[test]
fn a_continuous_runner_refills_freed_rows_while_others_keep_running() {
    let (runner, rx) = continuous(2).unwrap();
    let h = runner.handle();
    // 200 steps and 3 steps take both rows; 4 waits for the short one to finish.
    h.submit(item(200)).unwrap();
    h.submit(item(3)).unwrap();
    h.submit(item(4)).unwrap();
    let seen = events(&rx, 3);
    let pos = |e: &Event| seen.iter().position(|x| x == e).unwrap();
    assert!(
        pos(&Event::Admit(vec![4])) > pos(&Event::Done(3)),
        "{seen:?}"
    );
    assert!(
        pos(&Event::Admit(vec![4])) < pos(&Event::Done(200)),
        "{seen:?}"
    );
    assert!(pos(&Event::Done(4)) < pos(&Event::Done(200)), "{seen:?}");
    runner.shutdown(WAIT).unwrap();
}

#[test]
fn a_continuous_runner_finishes_queued_and_in_flight_work_at_shutdown() {
    let (runner, rx) = continuous(1).unwrap();
    let h = runner.handle();
    for i in [30, 2, 5] {
        h.submit(item(i)).unwrap();
    }
    runner.shutdown(WAIT).unwrap();
    let mut done: Vec<u32> = rx
        .try_iter()
        .filter_map(|e| match e {
            Event::Done(i) => Some(i),
            Event::Admit(_) => None,
        })
        .collect();
    done.sort_unstable();
    assert_eq!(done, [2, 5, 30]);
    assert!(matches!(h.submit(item(1)), Err(SubmitError::Closed(1))));
}

#[test]
fn a_setup_that_never_drives_closes_the_runner() {
    let runner = ModelRunner::<u32, ()>::spawn_continuous(
        ModelId::new("broken"),
        core(8, HOUR, 64),
        Arc::default(),
        Arc::new(SystemClock),
        |_driver| {},
    )
    .unwrap();
    let h = runner.handle();
    runner.shutdown(WAIT).unwrap();
    assert!(matches!(h.submit(item(1)), Err(SubmitError::Closed(1))));
}
