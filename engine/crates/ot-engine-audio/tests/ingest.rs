//! Fetch and decode end to end, through the sandboxed ffmpeg child and an in-memory object store.

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]

mod common;

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use object_store::memory::InMemory;
use object_store::path::Path as ObjectPath;
use object_store::{ObjectStore, ObjectStoreExt as _, PutPayload};
use ot_engine_audio::decoder::{ContainerKind, Decoder};
use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ingest::{
    DecodeParams, Ingest, IngestConfig, IngestError, JobHandle, SourceSpec,
};
use ot_engine_audio::metrics::{DecodeMetrics, FailureReason};
use ot_engine_audio::source::HttpTimeouts;
use ot_engine_audio::spool::{PcmFormat, SpoolDir};
use ot_engine_audio::ssrf::SsrfPolicy;
use ot_engine_core::AudioSeconds;
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

use common::{Recorder, decoder, make, tone};

#[derive(Default)]
struct Counting {
    first_audio: AtomicUsize,
    container: Mutex<Option<ContainerKind>>,
    pcm_bytes: Mutex<i64>,
    read_object: Mutex<(u64, u64)>,
}

impl DecodeMetrics for Counting {
    fn failure(&self, _: FailureReason) {}
    fn first_audio(&self, container: ContainerKind, _: Duration) {
        *self.container.lock().unwrap() = Some(container);
        self.first_audio.fetch_add(1, Ordering::SeqCst);
    }
    fn decoded(&self, _: Duration, _: Duration) {}
    fn bytes(&self, read: u64, object: u64) {
        *self.read_object.lock().unwrap() = (read, object);
    }
    fn host_pcm_bytes(&self, _: PcmFormat, delta: i64) {
        *self.pcm_bytes.lock().unwrap() += delta;
    }
    fn unreaped_children(&self, _: i64) {}
}

struct Job {
    handle: JobHandle,
    progress: Arc<Mutex<Vec<f32>>>,
    corrected: Arc<Mutex<Vec<AudioSeconds>>>,
    cancel: CancellationToken,
}

fn job() -> Job {
    let cancel = CancellationToken::new();
    let progress = Arc::new(Mutex::new(Vec::new()));
    let corrected = Arc::new(Mutex::new(Vec::new()));
    let (p, c) = (Arc::clone(&progress), Arc::clone(&corrected));
    let handle = JobHandle {
        cancel: cancel.clone(),
        deadline: Instant::now() + Duration::from_secs(60),
        progress: Box::new(move |f| p.lock().unwrap().push(f)),
        correct_duration: Box::new(move |d| c.lock().unwrap().push(d)),
    };
    Job {
        handle,
        progress,
        corrected,
        cancel,
    }
}

struct Env {
    ingest: Ingest,
    metrics: Arc<Counting>,
    recorder: Arc<Recorder>,
    scratch: tempfile::TempDir,
    uploads: tempfile::TempDir,
    _spool: tempfile::TempDir,
    _work: tempfile::TempDir,
}

async fn env(object: Option<Vec<u8>>) -> Env {
    let scratch = tempfile::tempdir().unwrap();
    let uploads = tempfile::tempdir().unwrap();
    let spool_tmp = tempfile::tempdir().unwrap();
    let store = Arc::new(InMemory::new());
    if let Some(bytes) = object {
        store
            .put(&ObjectPath::from("media/a.mp4"), PutPayload::from(bytes))
            .await
            .unwrap();
    }
    let recorder = Arc::new(Recorder::default());
    let metrics = Arc::new(Counting::default());
    let cfg = IngestConfig {
        scratch_root: scratch.path().to_path_buf(),
        upload_root: Some(uploads.path().to_path_buf()),
        ssrf: Arc::new(SsrfPolicy::default()),
        http: HttpTimeouts {
            connect: Duration::from_secs(1),
            read: Duration::from_secs(1),
            total: Duration::from_secs(2),
            max_retries: 0,
        },
        object_store: Some(store as Arc<dyn ObjectStore>),
        min_rt_factor: 20.0,
        unknown_duration: AudioSeconds(3600.0),
        address_space_mib: 1024,
        wall_clock: Duration::from_secs(60),
        max_samples: u64::MAX,
    };
    let spool = SpoolDir::new(
        spool_tmp.path().to_path_buf(),
        1 << 30,
        Duration::from_secs(2),
    );
    let work = tempfile::tempdir().unwrap();
    let decoder: Arc<dyn Decoder> = Arc::new(decoder(work.path(), &recorder));
    let ingest = Ingest::new(cfg, decoder, spool, metrics.clone());
    Env {
        ingest,
        metrics,
        recorder,
        scratch,
        uploads,
        _spool: spool_tmp,
        _work: work,
    }
}

fn object() -> SourceSpec {
    SourceSpec::Object {
        key: "media/a.mp4".into(),
        version: None,
    }
}

fn params(format: PcmFormat) -> DecodeParams {
    DecodeParams {
        audio_stream_index: 0,
        declared_duration: None,
        spool_format: format,
    }
}

/// 12.5 s of a tone as a canonical 16 kHz mono s16 WAV: the decode must reproduce its samples.
fn wav_12_5s() -> Vec<u8> {
    make(
        "tone.wav",
        &[
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=12.5:r=16000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
        ],
    )
}

#[tokio::test]
async fn an_object_is_fetched_decoded_into_the_spool_and_measured() {
    let bytes = wav_12_5s();
    let size = bytes.len() as u64;
    let env = env(Some(bytes.clone())).await;
    let job = job();
    let fetched = env.ingest.fetch(&object(), &job.handle).await.unwrap();
    assert_eq!(fetched.size(), size);
    let decoded = env
        .ingest
        .decode(
            fetched,
            DecodeParams {
                declared_duration: Some(AudioSeconds(12.5)),
                ..params(PcmFormat::F32)
            },
            &job.handle,
        )
        .await
        .unwrap();

    assert_eq!(decoded.spool.len_samples(), 200_000);
    let expected: Vec<i16> = hound::WavReader::new(std::io::Cursor::new(bytes))
        .unwrap()
        .samples::<i16>()
        .map(Result::unwrap)
        .collect();
    let mut head = [0f32; 3];
    decoded.spool.read_f32(250..253, &mut head).unwrap();
    let expect: Vec<f32> = expected[250..253]
        .iter()
        .map(|&s| f32::from(s) / 32768.0)
        .collect();
    assert_eq!(head.to_vec(), expect);
    assert_eq!(
        decoded
            .waveforms
            .iter()
            .map(|w| w.data.len())
            .collect::<Vec<_>>(),
        [500, 1000, 2000]
    );
    assert_eq!(decoded.facts.object_bytes, size);
    // Read once, front to back, plus the box-header probe (`ffmpeg::input::needs_seeking`).
    assert!(
        (size..=size + 64).contains(&decoded.facts.bytes_read),
        "{:?}",
        decoded.facts
    );

    // admission is told the real duration, last
    let corrected = job.corrected.lock().unwrap().clone();
    assert!(
        (corrected.last().unwrap().0 - 12.5).abs() < 1e-9,
        "{corrected:?}"
    );
    assert!(!job.progress.lock().unwrap().is_empty());
    // the first-audio metric is emitted once per job, the gauge is up while the recording lives
    assert_eq!(env.metrics.first_audio.load(Ordering::SeqCst), 1);
    assert_eq!(
        *env.metrics.container.lock().unwrap(),
        Some(ContainerKind::Wav)
    );
    assert_eq!(*env.metrics.pcm_bytes.lock().unwrap(), 800_000);
    assert_eq!(
        *env.metrics.read_object.lock().unwrap(),
        (decoded.facts.bytes_read, size)
    );
    drop(decoded);
    assert_eq!(*env.metrics.pcm_bytes.lock().unwrap(), 0);
}

#[tokio::test]
async fn first_audio_metric_is_emitted_once_per_job() {
    let mut a = tone(5);
    a.extend(["-c:a".to_owned(), "flac".to_owned()]);
    let a: Vec<&str> = a.iter().map(String::as_str).collect();
    let env = env(Some(make("tone.flac", &a))).await;
    let job = job();
    let fetched = env.ingest.fetch(&object(), &job.handle).await.unwrap();
    env.ingest
        .decode(fetched, params(PcmFormat::S16), &job.handle)
        .await
        .unwrap();
    assert_eq!(env.metrics.first_audio.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn a_canonical_scratch_wav_is_adopted_without_starting_a_child() {
    let env = env(None).await;
    let fixture = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../backend/tests/fixtures/media/sample_short.wav");
    std::fs::copy(&fixture, env.scratch.path().join("in.wav")).unwrap();
    let job = job();
    let spec = SourceSpec::ScratchPath(env.scratch.path().join("in.wav"));
    let fetched = env.ingest.fetch(&spec, &job.handle).await.unwrap();
    let decoded = env
        .ingest
        .decode(fetched, params(PcmFormat::S16), &job.handle)
        .await
        .unwrap();
    assert_eq!(decoded.spool.len_samples(), 160_000);
    assert_eq!(decoded.probe.container, ContainerKind::Wav);
    let expected: Vec<i16> = hound::WavReader::open(&fixture)
        .unwrap()
        .samples::<i16>()
        .map(Result::unwrap)
        .collect();
    let mut got = vec![0i16; expected.len()];
    decoded.spool.read_s16(0..160_000, &mut got).unwrap();
    assert_eq!(got, expected);
    assert!(
        env.recorder.reaped.lock().unwrap().is_empty(),
        "no child was started"
    );
}

#[tokio::test]
async fn an_upload_under_the_upload_root_is_read_and_cannot_escape_it() {
    let env = env(None).await;
    let fixture = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../backend/tests/fixtures/media/sample_short.wav");
    std::fs::copy(&fixture, env.uploads.path().join("up.wav")).unwrap();
    let job = job();
    let spec = SourceSpec::ScratchPath(env.uploads.path().join("up.wav"));
    let fetched = env.ingest.fetch(&spec, &job.handle).await.unwrap();
    let decoded = env
        .ingest
        .decode(fetched, params(PcmFormat::S16), &job.handle)
        .await
        .unwrap();
    assert_eq!(decoded.spool.len_samples(), 160_000);
    let escape = SourceSpec::ScratchPath(env.uploads.path().join("../../etc/passwd"));
    let err = env.ingest.fetch(&escape, &job.handle).await.err();
    assert!(
        matches!(err, Some(IngestError::Decode(DecodeError::Source(_)))),
        "{err:?}"
    );
}

#[tokio::test]
async fn a_scratch_path_outside_the_root_and_a_missing_object_are_refused() {
    let env = env(None).await;
    let job = job();
    let outside = SourceSpec::ScratchPath("/etc/passwd".into());
    let err = env.ingest.fetch(&outside, &job.handle).await.err();
    assert!(
        matches!(err, Some(IngestError::Decode(DecodeError::Source(_)))),
        "{err:?}"
    );
    let err = env.ingest.fetch(&object(), &job.handle).await.err();
    assert!(
        matches!(err, Some(IngestError::Decode(DecodeError::Source(_)))),
        "{err:?}"
    );
    let url = SourceSpec::PresignedUrl("http://169.254.169.254/latest".into());
    let err = env.ingest.fetch(&url, &job.handle).await.err();
    assert!(
        matches!(err, Some(IngestError::Decode(DecodeError::Source(_)))),
        "{err:?}"
    );
}

#[tokio::test]
async fn cancelling_the_job_ends_the_decode_and_the_child() {
    let mut a = tone(600);
    a.extend(["-c:a".to_owned(), "flac".to_owned()]);
    let a: Vec<&str> = a.iter().map(String::as_str).collect();
    let env = env(Some(make("long.flac", &a))).await;
    let job = job();
    let fetched = env.ingest.fetch(&object(), &job.handle).await.unwrap();
    let cancel = job.cancel.clone();
    tokio::spawn(async move {
        tokio::time::sleep(Duration::from_millis(300)).await;
        cancel.cancel();
    });
    let err = env
        .ingest
        .decode(fetched, params(PcmFormat::S16), &job.handle)
        .await
        .err();
    assert!(
        matches!(err, Some(IngestError::Decode(DecodeError::Cancelled))),
        "{err:?}"
    );
    for _ in 0..200 {
        if !env.recorder.reaped.lock().unwrap().is_empty() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    assert_eq!(
        env.recorder.reaped.lock().unwrap().len(),
        1,
        "the child was reaped"
    );
}

#[tokio::test]
async fn a_child_failure_surfaces_as_the_decode_error() {
    let noise: Vec<u8> = (0..512u32)
        .map(|i| (i.wrapping_mul(2_654_435_761) >> 24) as u8)
        .collect();
    let env = env(Some(noise)).await;
    let job = job();
    let fetched = env.ingest.fetch(&object(), &job.handle).await.unwrap();
    let err = env
        .ingest
        .decode(fetched, params(PcmFormat::S16), &job.handle)
        .await
        .err();
    assert!(
        matches!(err, Some(IngestError::Decode(DecodeError::Corrupt))),
        "{err:?}"
    );
}
