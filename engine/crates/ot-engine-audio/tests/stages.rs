//! The ingest stages through the engine core's `Stage` trait and a real admission controller.

#![expect(clippy::unwrap_used, reason = "tests assert by panicking")]

mod common;

use std::sync::Arc;
use std::time::Duration;

use object_store::memory::InMemory;
use object_store::path::Path as ObjectPath;
use object_store::{ObjectStore, ObjectStoreExt as _, PutPayload};
use ot_engine_audio::ingest::{DecodeParams, Ingest, IngestConfig, SourceSpec};
use ot_engine_audio::metrics::NoMetrics;
use ot_engine_audio::source::HttpTimeouts;
use ot_engine_audio::spool::{PcmFormat, SpoolDir};
use ot_engine_audio::ssrf::SsrfPolicy;
use ot_engine_audio::stage::{DecodeStage, FetchInput, FetchStage};
use ot_engine_core::admission::NoDeviceArena;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{
    Admission, AdmissionLimits, AudioSeconds, Class, EngineError, FairnessKey, JobCtx, JobId,
    JobSpec, Readiness, Stage, StageName,
};
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

struct Env {
    fetch: FetchStage,
    decode: DecodeStage,
    admission: Admission,
    size: usize,
    _dirs: (tempfile::TempDir, tempfile::TempDir, tempfile::TempDir),
}

/// 7.5 s of a tone as 16 kHz mono WAV, or a container that does not parse.
async fn env(valid: bool) -> Env {
    let scratch = tempfile::tempdir().unwrap();
    let spool_dir = tempfile::tempdir().unwrap();
    let store = Arc::new(InMemory::new());
    let bytes = if valid {
        common::make(
            "tone.wav",
            &[
                "-f",
                "lavfi",
                "-i",
                "sine=f=440:d=7.5:r=16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
            ],
        )
    } else {
        (0..512u32)
            .map(|i| (i.wrapping_mul(2_654_435_761) >> 24) as u8)
            .collect()
    };
    let size = bytes.len();
    store
        .put(&ObjectPath::from("a.mp4"), PutPayload::from(bytes))
        .await
        .unwrap();
    let recorder = Arc::new(common::Recorder::default());
    let work = tempfile::tempdir().unwrap();
    let cfg = IngestConfig {
        scratch_root: scratch.path().to_path_buf(),
        upload_root: None,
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
        spool_dir.path().to_path_buf(),
        1 << 30,
        Duration::from_secs(2),
    );
    let ingest = Arc::new(Ingest::new(
        cfg,
        Arc::new(common::decoder(work.path(), &recorder)),
        spool,
        Arc::new(NoMetrics),
    ));
    let readiness = Readiness::new();
    readiness.set_ready();
    let admission = Admission::new(
        AdmissionLimits {
            max_audio_seconds_in_flight: 100_000.0,
            unknown_duration_s: 3600.0,
        },
        readiness,
        Arc::new(NoDeviceArena),
        Arc::new(EngineMetrics::default()),
    );
    Env {
        fetch: FetchStage::new(Arc::clone(&ingest)),
        decode: DecodeStage::new(ingest),
        admission,
        size,
        _dirs: (scratch, spool_dir, work),
    }
}

fn ctx(env: &Env) -> (JobCtx, CancellationToken) {
    let spec = JobSpec {
        id: JobId(uuid::Uuid::new_v4()),
        file_ref: uuid::Uuid::new_v4(),
        class: Class::Bulk,
        fairness: FairnessKey::default(),
        declared_duration: None,
        deadline: Duration::from_secs(60),
        device_bytes: 0,
    };
    let permit = env.admission.try_admit(&spec).unwrap();
    let cancel = CancellationToken::new();
    let (ctx, _progress) = JobCtx::new(
        &spec,
        &permit,
        cancel.clone(),
        Instant::now() + Duration::from_secs(60),
    );
    (ctx, cancel)
}

fn input() -> FetchInput {
    FetchInput {
        spec: SourceSpec::Object {
            key: "a.mp4".into(),
            version: None,
        },
        params: DecodeParams {
            audio_stream_index: 0,
            declared_duration: None,
            spool_format: PcmFormat::F32,
        },
    }
}

#[tokio::test]
async fn the_stages_decode_record_timings_and_correct_the_admission_charge() {
    let env = env(true).await;
    let (ctx, _cancel) = ctx(&env);
    assert_eq!(
        env.admission.snapshot().inflight_audio_s,
        3600.0,
        "charged at the unknown duration"
    );
    assert_eq!(env.fetch.name(), StageName::Fetch);
    let fetched = env.fetch.run(&ctx, input()).await.unwrap();
    let decoded = env.decode.run(&ctx, fetched).await.unwrap();
    assert_eq!(decoded.spool.len_samples(), 120_000);

    let timings = ctx.meter.snapshot();
    let stages: Vec<StageName> = timings.seconds.iter().map(|(s, _)| *s).collect();
    assert_eq!(stages, [StageName::Fetch, StageName::Decode]);
    assert_eq!(timings.decode.object_bytes, env.size as u64);
    assert!(timings.decode.bytes_read >= env.size as u64 && timings.decode.first_audio_s > 0.0);
    let charged = env.admission.snapshot().inflight_audio_s;
    assert!(
        (charged - 7.5).abs() < 1e-9,
        "charged {charged} after the real duration"
    );
}

#[tokio::test]
async fn failures_reach_the_client_with_the_status_the_stage_chose() {
    let env = env(false).await;
    let (ctx, _cancel) = ctx(&env);
    let fetched = env.fetch.run(&ctx, input()).await.unwrap();
    let err = env.decode.run(&ctx, fetched).await.err().unwrap();
    assert!(
        matches!(&err, EngineError::InvalidArgument(m) if m.0.contains("corrupted")),
        "{err:?}"
    );

    let (ctx2, cancel) = (ctx.clone(), ctx.cancel.clone());
    cancel.cancel();
    let err = env.fetch.run(&ctx2, input()).await.err().unwrap();
    assert!(matches!(err, EngineError::Cancelled), "{err:?}");
}
