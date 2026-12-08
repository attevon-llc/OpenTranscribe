//! The segmented archive against an in-memory store, with a wrapper that fails, holds back or
//! counts PUTs.

use std::collections::BTreeMap;
use std::fmt;
use std::sync::Mutex;
use std::time::Instant;

use bytes::Bytes;
use futures_util::StreamExt as _;
use futures_util::stream::BoxStream;
use object_store::memory::InMemory;
use object_store::path::Path as ObjectPath;
use object_store::{
    CopyOptions, GetOptions, GetResult, ListResult, MultipartUpload, ObjectMeta,
    ObjectStoreExt as _, PutMultipartOptions, PutOptions, PutPayload, PutResult,
};
use sha2::{Digest, Sha256};
use tokio::sync::{Semaphore, mpsc};

use super::*;
use crate::parts::ArchiveHole;
use crate::protocol::{DegradedWhat, ServerEvent};
use crate::sink::EventSink;

const FILE: &str = "0b2c4e6a-1d3f-4a5b-8c7d-9e0f1a2b3c4d";

/// An in-memory store whose PUTs can fail for chosen first samples, wait at a gate, and are
/// counted per key.
#[derive(Debug)]
struct TestStore {
    inner: InMemory,
    fail: Vec<u64>,
    gate: Option<Semaphore>,
    attempts: Mutex<BTreeMap<String, u32>>,
    entered: Option<mpsc::Sender<u64>>,
}

impl TestStore {
    fn new() -> Self {
        Self {
            inner: InMemory::new(),
            fail: Vec::new(),
            gate: None,
            attempts: Mutex::new(BTreeMap::new()),
            entered: None,
        }
    }

    fn attempts(&self) -> BTreeMap<String, u32> {
        self.attempts.lock().map(|a| a.clone()).unwrap_or_default()
    }

    /// `(key, body)` of every object, in key order.
    async fn objects(&self) -> Vec<(String, Bytes)> {
        let mut metas: Vec<ObjectMeta> = self
            .inner
            .list(None)
            .map(|m| m.expect("meta"))
            .collect()
            .await;
        metas.sort_by(|a, b| a.location.cmp(&b.location));
        let mut out = Vec::new();
        for m in metas {
            let body = self.inner.get(&m.location).await.expect("get");
            out.push((m.location.to_string(), body.bytes().await.expect("bytes")));
        }
        out
    }
}

impl fmt::Display for TestStore {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("TestStore")
    }
}

#[async_trait::async_trait]
impl ObjectStore for TestStore {
    async fn put_opts(
        &self,
        location: &ObjectPath,
        payload: PutPayload,
        opts: PutOptions,
    ) -> object_store::Result<PutResult> {
        let key = location.to_string();
        if let Ok(mut a) = self.attempts.lock() {
            *a.entry(key.clone()).or_default() += 1;
        }
        let first = parse_segment_key(&key).map_or(u64::MAX, |(_, n)| n);
        if let Some(tx) = &self.entered {
            let _sent = tx.send(first).await;
        }
        if let Some(gate) = &self.gate {
            gate.acquire().await.expect("gate").forget();
        }
        if self.fail.contains(&first) {
            return Err(object_store::Error::Generic {
                store: "test",
                source: "refused by the test".into(),
            });
        }
        self.inner.put_opts(location, payload, opts).await
    }

    async fn put_multipart_opts(
        &self,
        location: &ObjectPath,
        opts: PutMultipartOptions,
    ) -> object_store::Result<Box<dyn MultipartUpload>> {
        self.inner.put_multipart_opts(location, opts).await
    }

    async fn get_opts(
        &self,
        location: &ObjectPath,
        options: GetOptions,
    ) -> object_store::Result<GetResult> {
        self.inner.get_opts(location, options).await
    }

    fn delete_stream(
        &self,
        locations: BoxStream<'static, object_store::Result<ObjectPath>>,
    ) -> BoxStream<'static, object_store::Result<ObjectPath>> {
        self.inner.delete_stream(locations)
    }

    fn list(
        &self,
        prefix: Option<&ObjectPath>,
    ) -> BoxStream<'static, object_store::Result<ObjectMeta>> {
        self.inner.list(prefix)
    }

    async fn list_with_delimiter(
        &self,
        prefix: Option<&ObjectPath>,
    ) -> object_store::Result<ListResult> {
        self.inner.list_with_delimiter(prefix).await
    }

    async fn copy_opts(
        &self,
        from: &ObjectPath,
        to: &ObjectPath,
        options: CopyOptions,
    ) -> object_store::Result<()> {
        self.inner.copy_opts(from, to, options).await
    }
}

/// Settings in samples (tests use small segments), retries without a real wait.
fn settings(segment: u64, max_pending: u64, retries: u32, delayed_after: u64) -> ArchiveSettings {
    ArchiveSettings {
        segment_samples: segment,
        max_pending_samples: max_pending,
        segment_retries: retries,
        delayed_after_samples: delayed_after,
        retry_backoff: Duration::from_millis(1),
        drain: Duration::from_secs(5),
    }
}

fn open(store: &Arc<TestStore>, s: ArchiveSettings) -> (Box<dyn ArchiveSession>, EventSink) {
    let sink = EventSink::new();
    let archive = LiveArchive::new(Arc::clone(store) as Arc<dyn ObjectStore>, s);
    let session = archive
        .open(&ArchiveCfg {
            session_uuid: "s".to_owned(),
            file_uuid: FILE.to_owned(),
            session_token: "t".to_owned(),
            sink: sink.clone(),
        })
        .expect("open");
    (session, sink)
}

fn key(first: u64) -> String {
    segment_key(FILE, first).expect("key")
}

/// Feeds `samples` from `from` in 100 ms frames; sample `i` is `i as i16` (wrapping).
fn feed(s: &mut dyn ArchiveSession, from: u64, samples: u64) {
    let mut at = from;
    while at < from + samples {
        let n = 1600.min(from + samples - at);
        let frame: Vec<i16> = (at..at + n).map(|i| i as i16).collect();
        s.on_frame(at, &frame);
        at += n;
    }
}

fn degraded(sink: &EventSink) -> Vec<(DegradedWhat, Option<f64>, Option<f64>)> {
    sink.drain()
        .into_iter()
        .filter_map(|f| match f.event {
            ServerEvent::Degraded { what, from, to } => Some((what, from, to)),
            _ => None,
        })
        .collect()
}

/// The archive's `degraded` and `recovered` events, in order.
fn archive_events(sink: &EventSink) -> Vec<ServerEvent> {
    sink.drain()
        .into_iter()
        .map(|f| f.event)
        .filter(|e| {
            matches!(
                e,
                ServerEvent::Degraded { .. } | ServerEvent::Recovered { .. }
            )
        })
        .collect()
}

const fn delayed() -> ServerEvent {
    ServerEvent::Degraded {
        what: DegradedWhat::ArchiveDelayed,
        from: None,
        to: None,
    }
}

const fn caught_up() -> ServerEvent {
    ServerEvent::Recovered {
        what: DegradedWhat::ArchiveDelayed,
    }
}

fn hex(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

#[tokio::test]
async fn twenty_five_seconds_are_three_segment_objects_keyed_by_first_sample() {
    let store = Arc::new(TestStore::new());
    let (mut s, sink) = open(&store, ArchiveSettings::default());
    feed(s.as_mut(), 0, 400_000);
    let out = s.finish().await;
    let objects = store.objects().await;
    let keys: Vec<(String, usize)> = objects.iter().map(|(k, b)| (k.clone(), b.len())).collect();
    assert_eq!(
        keys,
        [
            (key(0), 320_000),
            (key(160_000), 320_000),
            (key(320_000), 160_000),
        ]
    );
    assert_eq!(out.object_prefix, format!("live-parts/{FILE}/"));
    assert_eq!((out.total_samples, out.segments), (400_000, 3));
    assert!(out.holes.is_empty() && out.complete);
    let all: Vec<u8> = objects.iter().flat_map(|(_, b)| b.to_vec()).collect();
    assert_eq!(out.pcm_sha256, hex(&all));
    assert!(degraded(&sink).is_empty());
}

#[tokio::test]
async fn a_crash_leaves_every_full_segment_readable() {
    let (tx, mut rx) = mpsc::channel(8);
    let store = Arc::new(TestStore {
        entered: Some(tx),
        ..TestStore::new()
    });
    let (mut s, _sink) = open(&store, settings(1000, 4000, 0, 4000));
    feed(s.as_mut(), 0, 2500);
    // Two full segments are handed on at once; the third is still being filled.
    assert_eq!(rx.recv().await, Some(0));
    assert_eq!(rx.recv().await, Some(1000));
    drop(s);
    tokio::task::yield_now().await;
    let objects = store.objects().await;
    let keys: Vec<&str> = objects.iter().map(|(k, _)| k.as_str()).collect();
    assert_eq!(keys, [key(0), key(1000)]);
}

#[tokio::test]
async fn a_failing_segment_is_retried_then_becomes_a_hole_and_the_rest_is_kept() {
    let store = Arc::new(TestStore {
        fail: vec![160_000],
        ..TestStore::new()
    });
    let st = ArchiveSettings {
        retry_backoff: Duration::from_millis(1),
        ..ArchiveSettings::default()
    };
    let (mut s, sink) = open(&store, st);
    feed(s.as_mut(), 0, 400_000);
    let out = s.finish().await;
    assert_eq!(
        store.attempts().get(&key(160_000)),
        Some(&6),
        "one try and five retries"
    );
    let objects = store.objects().await;
    let keys: Vec<&str> = objects.iter().map(|(k, _)| k.as_str()).collect();
    assert_eq!(keys, [key(0), key(320_000)]);
    assert_eq!(
        out.holes,
        [ArchiveHole {
            first_sample: 160_000,
            samples: 160_000
        }]
    );
    assert!(!out.complete);
    assert_eq!((out.total_samples, out.segments), (400_000, 2));
    // The stream as assembly lays it out: the hole is silence of its length.
    let mut stream = objects[0].1.to_vec();
    stream.extend(std::iter::repeat_n(0_u8, 320_000));
    stream.extend_from_slice(&objects[1].1);
    assert_eq!(out.pcm_sha256, hex(&stream));
    assert_eq!(
        degraded(&sink),
        [(DegradedWhat::ArchiveLost, Some(10.0), Some(20.0))]
    );
}

#[tokio::test]
async fn a_full_queue_drops_the_oldest_queued_segment_and_keeps_time() {
    let (tx, mut rx) = mpsc::channel(8);
    let store = Arc::new(TestStore {
        gate: Some(Semaphore::new(0)),
        entered: Some(tx),
        ..TestStore::new()
    });
    let (mut s, sink) = open(&store, settings(1600, 3200, 0, 100_000));
    feed(s.as_mut(), 0, 1600);
    assert_eq!(rx.recv().await, Some(0), "segment 0 is being written");
    // Segment 0 in flight plus 1600 queued is the limit; the next drops the queued one.
    feed(s.as_mut(), 1600, 3200);
    assert_eq!(
        degraded(&sink),
        [(DegradedWhat::ArchiveLost, Some(0.1), Some(0.2))]
    );
    store.gate.as_ref().expect("gate").add_permits(100);
    let out = s.finish().await;
    let keys: Vec<String> = store.objects().await.into_iter().map(|(k, _)| k).collect();
    assert_eq!(
        keys,
        [key(0), key(3200)],
        "the segment after the hole keeps its place"
    );
    assert_eq!(
        out.holes,
        [ArchiveHole {
            first_sample: 1600,
            samples: 1600
        }]
    );
    assert_eq!((out.total_samples, out.segments), (4800, 2));
}

#[tokio::test]
async fn a_slow_store_never_blocks_the_reader_and_the_delay_is_reported_once() {
    let store = Arc::new(TestStore {
        gate: Some(Semaphore::new(0)),
        ..TestStore::new()
    });
    let (mut s, sink) = open(&store, settings(1600, 160_000, 0, 8000));
    let began = Instant::now();
    feed(s.as_mut(), 0, 96_000);
    assert!(
        began.elapsed() < Duration::from_secs(1),
        "on_frame waited on the store: {:?}",
        began.elapsed()
    );
    assert_eq!(
        degraded(&sink),
        [(DegradedWhat::ArchiveDelayed, None, None)]
    );
    store.gate.as_ref().expect("gate").add_permits(1000);
    let out = s.finish().await;
    assert!(out.complete, "{out:?}");
    assert_eq!(out.segments, 60);
    assert_eq!(archive_events(&sink), [caught_up()], "the queue drained");
}

#[tokio::test]
async fn the_delay_is_cleared_when_the_queue_drains_and_reported_again_on_the_next_build_up() {
    let store = Arc::new(TestStore {
        gate: Some(Semaphore::new(0)),
        ..TestStore::new()
    });
    let (mut s, sink) = open(&store, settings(100, 10_000, 0, 300));
    let gate = store.gate.as_ref().expect("gate");
    feed(s.as_mut(), 0, 500);
    gate.add_permits(5);
    // Single-threaded runtime: once five objects exist the uploader has settled all five.
    tokio::time::timeout(Duration::from_secs(5), async {
        while store.objects().await.len() < 5 {
            tokio::task::yield_now().await;
        }
    })
    .await
    .expect("five segments written");
    assert_eq!(
        archive_events(&sink),
        [delayed(), caught_up()],
        "cleared mid-session, not at the end"
    );
    feed(s.as_mut(), 500, 500);
    gate.add_permits(100);
    drop(s.finish().await);
    assert_eq!(archive_events(&sink), [delayed(), caught_up()]);
}

#[tokio::test]
async fn a_revoked_archive_writes_nothing_more() {
    let (tx, mut rx) = mpsc::channel(8);
    let store = Arc::new(TestStore {
        gate: Some(Semaphore::new(0)),
        entered: Some(tx),
        ..TestStore::new()
    });
    let (mut s, _sink) = open(&store, settings(100, 1000, 0, 1000));
    feed(s.as_mut(), 0, 500);
    assert_eq!(rx.recv().await, Some(0));
    s.abort().await;
    let tried = store.attempts();
    store.gate.as_ref().expect("gate").add_permits(100);
    for _ in 0..10 {
        tokio::task::yield_now().await;
    }
    assert_eq!(store.attempts(), tried, "no PUT after abort returned");
    assert!(store.objects().await.is_empty());
}

#[tokio::test]
async fn an_existing_segment_is_never_overwritten_nor_retried() {
    let store = Arc::new(TestStore::new());
    store
        .inner
        .put(&ObjectPath::from(key(0)), PutPayload::from_static(b"old"))
        .await
        .expect("seed");
    let (mut s, sink) = open(&store, settings(100, 1000, 5, 1000));
    feed(s.as_mut(), 0, 200);
    let out = s.finish().await;
    assert_eq!(store.attempts().get(&key(0)), Some(&1));
    assert_eq!(store.objects().await[0].1.as_ref(), b"old");
    assert_eq!(
        out.holes,
        [ArchiveHole {
            first_sample: 0,
            samples: 100
        }]
    );
    assert_eq!(out.segments, 1);
    assert_eq!(degraded(&sink).len(), 1, "archive_lost");
}

#[tokio::test]
async fn finish_gives_up_at_the_drain_deadline_and_reports_the_rest_as_holes() {
    let store = Arc::new(TestStore {
        gate: Some(Semaphore::new(0)),
        ..TestStore::new()
    });
    let mut st = settings(100, 1000, 0, 1000);
    st.drain = Duration::from_millis(50);
    let (mut s, _sink) = open(&store, st);
    feed(s.as_mut(), 0, 250);
    let out = s.finish().await;
    assert_eq!(
        out.holes,
        [ArchiveHole {
            first_sample: 0,
            samples: 250
        }]
    );
    assert_eq!((out.total_samples, out.segments), (250, 0));
    assert_eq!(out.pcm_sha256, hex(&[0; 500]));
}

#[tokio::test]
async fn a_long_gap_is_a_hole_and_no_loss_is_reported() {
    let store = Arc::new(TestStore::new());
    let (mut s, sink) = open(&store, settings(100_000, 200_000, 0, 200_000));
    feed(s.as_mut(), 0, 100);
    feed(s.as_mut(), 50_000, 100);
    let out = s.finish().await;
    let keys: Vec<String> = store.objects().await.into_iter().map(|(k, _)| k).collect();
    assert_eq!(keys, [key(0), key(50_000)]);
    assert_eq!(
        out.holes,
        [ArchiveHole {
            first_sample: 100,
            samples: 49_900
        }]
    );
    assert_eq!(out.total_samples, 50_100);
    assert!(degraded(&sink).is_empty());
}

const GOLDEN: &str = include_str!("../../tests/fixtures/archive_keys_golden.json");
#[test]
fn segment_keys_match_the_golden_file_the_python_side_also_tests() {
    let g: serde_json::Value = serde_json::from_str(GOLDEN).expect("golden json");
    assert_eq!(g["parts_root"], PARTS_ROOT);
    assert_eq!(g["segment_extension"], SEGMENT_EXTENSION);
    assert_eq!(g["digits"], SEGMENT_DIGITS);
    assert_eq!(g["sample_rate"], SAMPLE_RATE);
    for c in g["cases"].as_array().expect("cases") {
        let uuid = c["file_uuid"].as_str().expect("uuid");
        let first = c["first_sample"].as_u64().expect("first_sample");
        let key = c["key"].as_str().expect("key");
        assert_eq!(segment_key(uuid, first).as_deref(), Some(key));
        assert_eq!(parse_segment_key(key), Some((uuid, first)));
    }
    let p = &g["prefixes"];
    assert_eq!(
        parts_prefix(p["file_uuid"].as_str().expect("uuid")),
        p["parts"]
    );
    for bad in g["unparseable"].as_array().expect("unparseable") {
        assert_eq!(parse_segment_key(bad.as_str().expect("key")), None, "{bad}");
    }
    assert_eq!(segment_key("u", 10_u64.pow(12)), None);
}
