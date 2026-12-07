//! Solo and concurrent output of native Whisper on a real card are bit-identical (owner rule;
//! contract BI-1 of plan `v080_whisper_loader_and_batch_invariance` section 4): a job decoded
//! alone and the same job decoded while other jobs share the decode lane give the same
//! [`WindowResult`]s, compared whole (tokens' text, segment and word times, probabilities,
//! scores and language; only the run's timings are left out).
//!
//! What changes between the runs is everything the contract says must not matter: the lane's
//! batch neighbours and row counts, the order windows are admitted in, and where a window's
//! features come from. The DevicePcm arena holds one 30 s page, so a job alone reads its window
//! from device pages while, beside two other jobs, some windows find the arena full and are
//! featurised on the host and uploaded (`exec::admit_windows`); the test checks that both paths
//! were taken. Before the WL-B fix (one cuBLASLt algorithm per product for every row count) the
//! engine's concurrent transcripts of AMI ES2004a and IS1009a differed from their solo runs
//! (`docs/benchmark-results/v080/wn/solo-vs-concurrent-identity.json`), and this test fails there;
//! it is the same check at the backend, on a short fixture, with no server or diarization around
//! it.
//!
//! Needs the `native-kernels` feature and a card; ignored everywhere else. GPU 1 only:
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_ENGINE_TEST_GPU_ORDINAL=0 \
//!   OT_ENGINE_TEST_GPU_HOST_INDEX=1 \
//!   OT_ENGINE_TEST_WHISPER_DIR=<dir with manifest.json and weights.safetensors> \
//!   OT_ENGINE_TEST_WHISPER_TOKENIZER=<tokenizer.json> \
//!     cargo test --release -p ot-engine-asr --features native-kernels --test native_concurrency_gpu \
//!     -- --include-ignored --nocapture
//!
//! Optional: `OT_ENGINE_TEST_BUDGET_MB` (the governor's budget, default 5120).

// Shared by several test binaries; this one runs the real export, not the synthetic Whisper
// (`model`, `options`, `run`, `submit`, `collect`).
#[expect(dead_code, reason = "helpers of the other native tests")]
mod native_support;

mod native_gpu_support;

use std::sync::Arc;
use std::time::Duration;

use native_gpu_support::{model_dir, number, open_card};
use native_support::{Res, audio, batcher, descriptor, windows};
use ot_engine_asr::testing::{FakePcm, job_ctx_for};
use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper, OnFault,
};
use ot_engine_asr::{
    AsrBackend, AsrOptions, PcmRead, Submission, WindowResult, WindowSpec, window_channel,
};
use ot_engine_core::{Class, FairnessKey};
use ot_engine_gpu::pcm::{PAGE_BYTES, PcmArena};
use ot_engine_gpu::{
    EvictingGovernor, ModelRegistry, RegistrySettings, Residency, SystemClock, VramBudget,
    VramProbe,
};
use ot_whisper::observe::{Direction, TransferCounts, TransferKind};
use tokio_util::sync::CancellationToken;

/// One job: its spool and its windows.
#[derive(Clone)]
struct Job {
    pcm: Arc<FakePcm>,
    windows: Vec<WindowSpec>,
}

/// The backend as the engine serves it: pinned in the card's registry, the decode lane of the
/// engine's defaults (8 groups, beam width 5, graphs) and a DevicePcm arena of one page.
fn backend(observer: Arc<TransferCounts>) -> Res<(NativeWhisper, tempfile::TempDir)> {
    let device = open_card()?;
    let dir = model_dir()?;
    let probe: Arc<dyn VramProbe> = device;
    let registry = ModelRegistry::new(
        Arc::new(EvictingGovernor::new(
            VramBudget {
                vram_budget_mb: number("OT_ENGINE_TEST_BUDGET_MB", 5120)?,
                headroom_mb: 256,
                reserved_external_mb: 0,
                pcm_arena_mb: 0,
            },
            probe,
        )?),
        Arc::new(SystemClock),
        RegistrySettings {
            min_residency: Duration::ZERO,
            load_wait: Duration::from_secs(60),
            load_order: Vec::new(),
        },
    );
    let on_fault: OnFault = Arc::new(|reason| eprintln!("FAULT: {reason}"));
    let whisper = NativeWhisper::start(
        descriptor()?,
        &NativeConfig {
            dir: dir.path().to_path_buf(),
            device: NativeDevice::Cuda { graphs: true },
            sizes: LaneSizes {
                groups: 8,
                width: 5,
                steps_per_check: 8,
            },
            batcher: batcher(256),
            budget: Budget {
                observer,
                pcm_arena: Some(PcmArena::new(PAGE_BYTES as u64)),
                ..Budget::default()
            },
            residence: NativeResidence::Registry {
                registry,
                residency: Residency::Pinned,
                class: Class::Bulk,
            },
        },
        on_fault,
    )?;
    Ok((whisper, dir))
}

/// v0.7.0's decode: beam 5, English, word times.
fn options() -> AsrOptions {
    AsrOptions {
        language: Some("en".into()),
        beam: 5,
        ..AsrOptions::default()
    }
}

/// Submits `jobs` at once, each reading its windows from its spool as the lane admits them, and
/// returns each job's results in window order with the run's timings cleared.
fn run_together(whisper: &NativeWhisper, jobs: &[&Job]) -> Res<Vec<Vec<WindowResult>>> {
    let mut streams = Vec::new();
    for (id, job) in (1u128..).zip(jobs) {
        let (ctx, permit) = job_ctx_for(
            id,
            Class::Bulk,
            FairnessKey::default(),
            CancellationToken::new(),
        )?;
        let (sink, stream) = window_channel(job.windows.len());
        let spool: Arc<dyn PcmRead> = job.pcm.clone();
        whisper.submit_shared(
            &ctx,
            spool,
            &options(),
            Submission {
                windows: job.windows.clone(),
                sink,
            },
        )?;
        streams.push((stream, permit, job.windows.len()));
    }
    let mut out = Vec::new();
    for (mut stream, _permit, n) in streams {
        let mut results = Vec::new();
        while let Some(outcome) = stream.blocking_recv() {
            let mut result = outcome?;
            result.stats = Default::default();
            results.push(result);
        }
        assert_eq!(results.len(), n, "every window answered once");
        results.sort_by_key(|r| r.index);
        out.push(results);
    }
    Ok(out)
}

/// The fixture's audio time-reversed and at half level: other speech-like windows, so the
/// neighbours' features and decodes differ from the job's own.
fn neighbour(samples: &[f32]) -> Arc<FakePcm> {
    Arc::new(FakePcm::complete(
        samples.iter().rev().map(|s| s * 0.5).collect(),
    ))
}

#[test]
#[ignore = "pending wave: needs a real GPU, the turbo export and its tokenizer"]
fn a_job_decodes_bit_identically_alone_and_beside_other_jobs() -> Res {
    let counts = Arc::new(TransferCounts::default());
    let (whisper, _dir) = backend(Arc::clone(&counts))?;
    let host_features = || counts.bytes(Direction::H2d, TransferKind::Features);
    let (pcm, chunks) = audio()?;
    let mut samples = vec![0.0; usize::try_from(pcm.watermark())?];
    pcm.read_f32(0..pcm.watermark(), &mut samples)?;
    let target = Job {
        pcm: Arc::clone(&pcm),
        windows: windows(&chunks, 1),
    };
    let reversed = Job {
        pcm: neighbour(&samples),
        windows: windows(&chunks, 1),
    };
    let paired = Job {
        pcm: Arc::clone(&pcm),
        windows: windows(&chunks, 2),
    };
    let alone: Vec<Vec<WindowResult>> = [&target, &reversed, &paired]
        .into_iter()
        .map(|job| run_together(&whisper, &[job]).map(|mut r| r.remove(0)))
        .collect::<Res<_>>()?;
    assert!(
        alone[0].iter().any(|w| !w.segments.as_slice().is_empty()),
        "the fixture decodes to text: {:?}",
        alone[0]
    );
    assert_eq!(host_features(), 0, "alone, every window reads device pages");
    // Two orders, so the job is admitted first and last among its neighbours.
    for (name, order) in [("job first", [0, 1, 2]), ("job last", [2, 1, 0])] {
        let jobs = [&target, &reversed, &paired];
        let together = run_together(&whisper, &order.map(|i| jobs[i]))?;
        for (got, i) in together.iter().zip(order) {
            assert_eq!(
                got, &alone[i],
                "{name}: job {i} beside the others differs from its solo run"
            );
        }
    }
    // Otherwise the runs above never took the host-featurised path they are meant to cover.
    let uploaded = host_features();
    eprintln!("features featurised on the host and uploaded beside the others: {uploaded} B");
    assert!(uploaded > 0, "no window found the one-page arena full");
    whisper.shutdown(Duration::from_secs(60))?;
    Ok(())
}
