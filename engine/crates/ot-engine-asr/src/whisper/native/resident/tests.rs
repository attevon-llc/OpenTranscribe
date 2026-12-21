//! The device thread over a fake frame: commands in order, a stalled thread times out and trips
//! the fault latch while a slow one that keeps ticking does not, a panic breaks the residency,
//! and `stop` ends the thread within its bound.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use ot_engine_gpu::batcher::Batch;
use ot_engine_gpu::runner::Continuous;

use super::{Device, DeviceLink, Exit, LinkError, OnFault, Progress, Reply, Resident};
use crate::whisper::native::exec::{Kind, Work};

const WAIT: Duration = Duration::from_secs(10);

/// What the fake's `step` does.
#[derive(Clone, Copy)]
enum Script {
    Normal,
    /// Sleeps this long without a tick.
    Stall(Duration),
    /// Works for `units` pieces of `each`, ticking after each (a slow CPU step).
    Slow {
        units: u32,
        each: Duration,
    },
    /// One slow piece with its tick, then a stall without one.
    SlowThenStall {
        each: Duration,
        stall: Duration,
    },
    Panic,
}

type Log = Arc<Mutex<Vec<String>>>;

fn push(log: &Log, line: &str) {
    log.lock()
        .unwrap_or_else(PoisonError::into_inner)
        .push(line.to_owned());
}

fn lines(log: &Log) -> Vec<String> {
    log.lock().unwrap_or_else(PoisonError::into_inner).clone()
}

/// Busy for its first two steps.
struct FakeExec {
    log: Log,
    script: Script,
    progress: Progress,
    steps: usize,
}

impl Continuous<Work, Kind> for FakeExec {
    fn room(&self) -> u32 {
        3
    }

    fn admit(&mut self, batch: Batch<Work, Kind>) {
        push(&self.log, &format!("admit {}", batch.items.len()));
    }

    fn step(&mut self) -> bool {
        match self.script {
            Script::Normal => {}
            Script::Stall(d) => std::thread::sleep(d),
            Script::Slow { units, each } => {
                for _ in 0..units {
                    std::thread::sleep(each);
                    self.progress.tick();
                }
            }
            Script::SlowThenStall { each, stall } => {
                std::thread::sleep(each);
                self.progress.tick();
                std::thread::sleep(stall);
            }
            Script::Panic => panic!("a fake step panicked"),
        }
        self.steps += 1;
        push(&self.log, "step");
        self.busy()
    }
}

impl Resident for FakeExec {
    fn busy(&self) -> bool {
        self.steps < 2
    }
}

struct FakeDevice {
    log: Log,
    script: Script,
}

impl Device for FakeDevice {
    fn with_resident(
        &mut self,
        _budget: Option<u64>,
        progress: &Progress,
        serve: &mut dyn FnMut(&mut dyn Resident) -> Exit,
    ) -> Result<Exit, String> {
        push(&self.log, "build");
        let mut exec = FakeExec {
            log: Arc::clone(&self.log),
            script: self.script,
            progress: progress.clone(),
            steps: 0,
        };
        let exit = serve(&mut exec);
        drop(exec);
        push(&self.log, "drop");
        Ok(exit)
    }
}

fn faults() -> (Arc<AtomicUsize>, OnFault) {
    let count = Arc::new(AtomicUsize::new(0));
    let seen = Arc::clone(&count);
    let on_fault: OnFault = Arc::new(move |_| {
        seen.fetch_add(1, Ordering::SeqCst);
    });
    (count, on_fault)
}

fn empty() -> Batch<Work, Kind> {
    Batch {
        key: Kind::Transcribe,
        items: Vec::new(),
    }
}

#[test]
fn commands_run_in_order_and_stop_drops_the_frame() {
    let log = Log::default();
    let (count, on_fault) = faults();
    let device = FakeDevice {
        log: Arc::clone(&log),
        script: Script::Normal,
    };
    let (link, thread) = DeviceLink::spawn(device, on_fault).unwrap();
    assert_eq!(link.step(WAIT), Err(LinkError::NotResident));
    assert_eq!(link.load(None, WAIT).unwrap(), 3);
    let admitted = link.admit(empty(), WAIT).unwrap();
    assert_eq!(
        admitted,
        Reply {
            busy: true,
            room: 3
        }
    );
    assert!(link.step(WAIT).unwrap().busy);
    assert!(!link.step(WAIT).unwrap().busy);
    link.stop();
    let started = Instant::now();
    thread.join(WAIT).unwrap();
    assert!(started.elapsed() < WAIT);
    assert_eq!(lines(&log), ["build", "admit 0", "step", "step", "drop"]);
    assert_eq!(count.load(Ordering::SeqCst), 0, "no fault");
    assert_eq!(link.step(WAIT), Err(LinkError::Gone));
    assert_eq!(
        count.load(Ordering::SeqCst),
        1,
        "a vanished thread is a fault"
    );
}

#[test]
fn a_stalled_thread_times_out_and_trips_the_fault_latch() {
    let log = Log::default();
    let (count, on_fault) = faults();
    let device = FakeDevice {
        log: Arc::clone(&log),
        script: Script::Stall(Duration::from_millis(400)),
    };
    let (link, thread) = DeviceLink::spawn(device, on_fault).unwrap();
    link.load(None, WAIT).unwrap();
    let short = Duration::from_millis(50);
    assert_eq!(link.step(short), Err(LinkError::Stalled(short)));
    assert_eq!(count.load(Ordering::SeqCst), 1);
    link.stop();
    thread.join(WAIT).unwrap();
    assert_eq!(lines(&log), ["build", "step", "drop"]);
}

#[test]
fn a_slow_step_that_keeps_making_progress_is_waited_for() {
    let log = Log::default();
    let (count, on_fault) = faults();
    // Eight ticked pieces of 100 ms: 800 ms in all, four times the stall bound, each well inside.
    let device = FakeDevice {
        log: Arc::clone(&log),
        script: Script::Slow {
            units: 8,
            each: Duration::from_millis(100),
        },
    };
    let (link, thread) = DeviceLink::spawn(device, on_fault).unwrap();
    link.load(None, WAIT).unwrap();
    let stall = Duration::from_millis(200);
    let started = Instant::now();
    let answer = link.step(stall);
    assert_eq!(
        answer,
        Ok(Reply {
            busy: true,
            room: 3
        }),
        "slow progress is not a hang"
    );
    assert!(started.elapsed() > stall * 3, "the step ran past the bound");
    assert_eq!(count.load(Ordering::SeqCst), 0, "no fault");
    link.stop();
    thread.join(WAIT).unwrap();
    assert_eq!(lines(&log), ["build", "step", "drop"]);
}

#[test]
fn a_step_that_stops_making_progress_trips_the_fault_latch() {
    let log = Log::default();
    let (count, on_fault) = faults();
    let device = FakeDevice {
        log: Arc::clone(&log),
        script: Script::SlowThenStall {
            each: Duration::from_millis(100),
            stall: Duration::from_millis(1500),
        },
    };
    let (link, thread) = DeviceLink::spawn(device, on_fault).unwrap();
    link.load(None, WAIT).unwrap();
    let stall = Duration::from_millis(200);
    let started = Instant::now();
    assert_eq!(link.step(stall), Err(LinkError::Stalled(stall)));
    // The clock restarted at the tick: the stall is caught one bound (plus a look) after it,
    // not when the stuck step would have answered.
    assert!(started.elapsed() < Duration::from_millis(1200));
    assert_eq!(count.load(Ordering::SeqCst), 1, "a stuck step is a fault");
    link.stop();
    thread.join(WAIT).unwrap();
}

#[test]
fn a_panic_breaks_the_residency_and_every_later_command() {
    let log = Log::default();
    let (count, on_fault) = faults();
    let device = FakeDevice {
        log: Arc::clone(&log),
        script: Script::Panic,
    };
    let (link, thread) = DeviceLink::spawn(device, on_fault).unwrap();
    link.load(None, WAIT).unwrap();
    assert!(matches!(link.step(WAIT), Err(LinkError::Broken(_))));
    assert_eq!(
        count.load(Ordering::SeqCst),
        1,
        "the panic is reported once"
    );
    assert!(matches!(
        link.admit(empty(), WAIT),
        Err(LinkError::Broken(_))
    ));
    assert!(matches!(link.step(WAIT), Err(LinkError::Broken(_))));
    assert_eq!(count.load(Ordering::SeqCst), 1);
    link.stop();
    thread.join(WAIT).unwrap();
    assert_eq!(lines(&log), ["build", "drop"]);
}

#[test]
fn a_thread_that_does_not_stop_in_time_is_reported() {
    let log = Log::default();
    let (_count, on_fault) = faults();
    let device = FakeDevice {
        log,
        script: Script::Stall(Duration::from_millis(400)),
    };
    let (link, thread) = DeviceLink::spawn(device, on_fault).unwrap();
    link.load(None, WAIT).unwrap();
    let _ = link.step(Duration::from_millis(10));
    link.stop();
    let bound = Duration::from_millis(20);
    assert_eq!(thread.join(bound), Err(LinkError::Timeout(bound)));
}

#[test]
fn unload_drops_the_frame_before_it_answers_and_a_load_builds_it_again() {
    let log = Log::default();
    let (count, on_fault) = faults();
    let device = FakeDevice {
        log: Arc::clone(&log),
        script: Script::Normal,
    };
    let (link, thread) = DeviceLink::spawn(device, on_fault).unwrap();
    link.load(Some(1 << 30), WAIT).unwrap();
    link.unload(WAIT).unwrap();
    assert_eq!(lines(&log), ["build", "drop"]);
    assert_eq!(link.step(WAIT), Err(LinkError::NotResident));
    link.load(Some(1 << 30), WAIT).unwrap();
    link.stop();
    thread.join(WAIT).unwrap();
    assert_eq!(lines(&log), ["build", "drop", "build", "drop"]);
    assert_eq!(count.load(Ordering::SeqCst), 0);
}
