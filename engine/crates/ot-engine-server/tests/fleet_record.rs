//! The fleet registry record through the real server: written once ready, refreshed on its
//! heartbeat, flipped to `draining` while admission still accepts, and deleted at the end.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers; a failed unwrap or a panic is a failed test"
)]

mod common;

use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use async_trait::async_trait;
use ot_engine_core::Readiness;
use ot_engine_server::registry_record::{KEY_PREFIX, RECORD_VERSION, Record, RecordStore};
use ot_engine_server::routes::{Components, RouteCtx};
use ot_engine_server::secret::Secret;
use ot_engine_server::serve::{self, Exit};
use tokio::sync::oneshot;

#[derive(Debug, Clone)]
enum Op {
    /// A record written, and whether admission was still open at that moment.
    Put {
        key: String,
        record: Box<Record>,
        ttl: Duration,
        admitting: bool,
    },
    Remove(String),
}

#[derive(Default)]
struct Memory {
    ops: Mutex<Vec<Op>>,
    readiness: OnceLock<Readiness>,
}

impl Memory {
    fn ops(&self) -> Vec<Op> {
        self.ops.lock().unwrap().clone()
    }

    fn puts(&self) -> Vec<(String, Record, Duration, bool)> {
        self.ops()
            .into_iter()
            .filter_map(|op| match op {
                Op::Put {
                    key,
                    record,
                    ttl,
                    admitting,
                } => Some((key, *record, ttl, admitting)),
                Op::Remove(_) => None,
            })
            .collect()
    }
}

#[async_trait]
impl RecordStore for Memory {
    async fn put(&self, key: &str, value: &str, ttl: Duration) -> Result<(), String> {
        let admitting = self.readiness.get().is_some_and(Readiness::is_ready);
        let record: Record = serde_json::from_str(value).map_err(|e| e.to_string())?;
        self.ops.lock().unwrap().push(Op::Put {
            key: key.to_owned(),
            record: Box::new(record),
            ttl,
            admitting,
        });
        Ok(())
    }

    async fn remove(&self, key: &str) -> Result<(), String> {
        self.ops.lock().unwrap().push(Op::Remove(key.to_owned()));
        Ok(())
    }
}

struct Running {
    store: Arc<Memory>,
    grpc_port: u16,
    stop: Option<oneshot::Sender<()>>,
    done: tokio::task::JoinHandle<Exit>,
}

async fn start(heartbeat_ttl_s: u64) -> Running {
    let mut settings = common::settings();
    settings.config.fleet.advertise_url = "http://ot-engine-b:8710".to_owned();
    settings.config.fleet.family = "cpu".to_owned();
    settings.config.fleet.heartbeat_ttl_s = heartbeat_ttl_s;
    let store = Arc::new(Memory::default());
    let secret = Secret::from_bytes(common::SECRET.as_bytes()).unwrap();
    let bound = serve::bind(settings, secret, |_: &RouteCtx<'_>, _: &mut Components| {
        Ok(())
    })
    .await
    .unwrap()
    .with_record_store(Arc::clone(&store) as Arc<dyn RecordStore>);
    store.readiness.set(bound.readiness()).unwrap();
    let grpc_port = bound.grpc_addr().unwrap().port();
    let (stop, stopped) = oneshot::channel::<()>();
    let done = tokio::spawn(bound.run(async move {
        let _ = stopped.await;
    }));
    Running {
        store,
        grpc_port,
        stop: Some(stop),
        done,
    }
}

async fn until(what: &str, mut cond: impl FnMut() -> bool) {
    for _ in 0..500 {
        if cond() {
            return;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    panic!("timed out waiting for {what}");
}

#[tokio::test]
async fn the_record_advertises_the_engine_once_it_is_ready() {
    let mut e = start(15).await;
    let store = Arc::clone(&e.store);
    until("a ready record", || store.puts().iter().any(|p| p.1.ready)).await;
    let (key, record, ttl, admitting) = store.puts().into_iter().find(|p| p.1.ready).unwrap();
    assert!(admitting);
    assert_eq!(key, format!("{KEY_PREFIX}{}", record.engine_id));
    assert_eq!(ttl, Duration::from_secs(15));
    assert_eq!(record.version, RECORD_VERSION);
    assert_eq!(record.address, "http://ot-engine-b:8710");
    assert_eq!(record.grpc, format!("ot-engine-b:{}", e.grpc_port));
    assert_eq!(record.family, "cpu");
    assert_eq!(record.live_name, "ot-engine");
    assert!(!record.draining);
    assert!(record.features.iter().any(|f| f == "admin.capacity"));
    assert!(record.free_audio_seconds > 0.0);
    assert_eq!(
        record
            .queue_depth
            .keys()
            .map(String::as_str)
            .collect::<Vec<_>>(),
        ["backfill", "bulk", "interactive"]
    );
    assert_eq!(record.ttl_s, 15);
    e.stop.take().unwrap().send(()).unwrap();
    assert_eq!(e.done.await.unwrap(), Exit::Clean);
    let ops = store.ops();
    let Some(Op::Remove(removed)) = ops.last() else {
        panic!("a clean stop did not delete the record: {ops:?}");
    };
    assert_eq!(*removed, key);
}

#[tokio::test]
async fn the_record_is_refreshed_every_third_of_its_ttl() {
    let mut e = start(3).await;
    let store = Arc::clone(&e.store);
    until("a first record", || !store.puts().is_empty()).await;
    tokio::time::sleep(Duration::from_millis(2_300)).await;
    // A beat at 0 s, 1 s and 2 s.
    assert!(store.puts().len() >= 3, "{:?}", store.ops());
    e.stop.take().unwrap().send(()).unwrap();
    e.done.await.unwrap();
}

#[tokio::test]
async fn draining_is_published_before_admission_stops_and_the_record_is_deleted_last() {
    let mut e = start(15).await;
    let store = Arc::clone(&e.store);
    until("a ready record", || store.puts().iter().any(|p| p.1.ready)).await;
    e.stop.take().unwrap().send(()).unwrap();
    assert_eq!(e.done.await.unwrap(), Exit::Clean);

    let ops = store.ops();
    let first_draining = ops
        .iter()
        .find_map(|op| match op {
            Op::Put {
                record, admitting, ..
            } if record.draining => Some(*admitting),
            _ => None,
        })
        .unwrap_or_else(|| panic!("no draining record: {ops:?}"));
    assert!(
        first_draining,
        "the draining record was written after admission had stopped: {ops:?}"
    );
    let Some(Op::Remove(removed)) = ops.last() else {
        panic!("the record was not deleted last: {ops:?}");
    };
    let Some(Op::Put { key, .. }) = ops.first() else {
        panic!("{ops:?}");
    };
    assert_eq!(removed, key);
}
