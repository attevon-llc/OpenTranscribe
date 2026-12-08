//! AlignAtt parity on a real card (plan `docs/design/v080_live_prior_art_plan.md` section 3, row
//! P8): the native backend's live AlignAtt updates emit, chunk by chunk, exactly the tokens
//! `ufal/SimulStreaming` emits in its computationally unaware simulation of the same recording
//! (`tests/fixtures/alignatt/alignatt.json`, written by `scripts/live_goldens/gen_alignatt.py`).
//!
//! The updates are driven as the reference's simulation drives its processor: one utterance from
//! the start of the clip, an update at every whole second (the last at the clip's end), each with
//! the tokens the earlier updates emitted forced and the previous update's attended frame, then
//! one last update over the whole clip (`finish`). The clip is at most 30 s, so the buffer is
//! never trimmed and the context stays empty.
//!
//! Needs the `native-kernels` feature, a card, the golden, the turbo export and the recording;
//! ignored everywhere else. GPU 1 only:
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_ENGINE_TEST_GPU_ORDINAL=0 \
//!   OT_ENGINE_TEST_GPU_HOST_INDEX=1 \
//!   OT_ENGINE_TEST_WHISPER_DIR=<dir with manifest.json and weights.safetensors> \
//!   OT_ENGINE_TEST_WHISPER_TOKENIZER=<tokenizer.json> \
//!   OT_ENGINE_TEST_ALIGNATT_AUDIO=<the 16 kHz recording the golden names> \
//!     cargo test --release -p ot-engine-asr --features native-kernels --test native_alignatt_gpu \
//!     -- --include-ignored --nocapture

// Shared by several test binaries; this one runs the real export, not the synthetic Whisper.
#[expect(dead_code, reason = "helpers of the other native tests")]
mod native_support;

mod native_gpu_support;

use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use native_gpu_support::{PENDING, model_dir, number, open_card, var};
use native_support::{Res, batcher, descriptor};
use ot_engine_asr::testing::{FakePcm, job_ctx};
use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper, OnFault,
};
use ot_engine_asr::{
    AlignAttRequest, AsrBackend, AsrOptions, PcmSource, Submission, WindowSpec, window_channel,
};
use ot_engine_core::Class;
use ot_engine_gpu::{
    EvictingGovernor, ModelRegistry, RegistrySettings, Residency, SystemClock, VramBudget,
    VramProbe,
};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use tokio_util::sync::CancellationToken;

const RATE: u64 = 16_000;

#[derive(Deserialize)]
struct Golden {
    header: Header,
    settings: Settings,
    clip: Clip,
    updates: Vec<Emitted>,
}

#[derive(Deserialize)]
struct Header {
    inputs: Vec<Input>,
}

#[derive(Deserialize)]
struct Input {
    sha256: String,
}

#[derive(Deserialize)]
struct Settings {
    min_chunk_size: f64,
    frame_threshold: u32,
    language: String,
}

#[derive(Deserialize)]
struct Clip {
    samples: u64,
}

#[derive(Deserialize, Debug, PartialEq)]
struct Emitted {
    end_s: f64,
    tokens: Vec<u32>,
}

fn golden() -> Res<Golden> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/alignatt/alignatt.json");
    let text = std::fs::read_to_string(&path)
        .map_err(|e| format!("{PENDING}: {}: {e}; run gen_alignatt.py", path.display()))?;
    Ok(serde_json::from_str(&text)?)
}

/// The recording the golden was made from, checked by its sha256, cut to the clip.
fn clip(golden: &Golden) -> Res<FakePcm> {
    let path = var("OT_ENGINE_TEST_ALIGNATT_AUDIO")?;
    let bytes = std::fs::read(&path)?;
    let sha: String = Sha256::digest(&bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let want = &golden
        .header
        .inputs
        .first()
        .ok_or("no input in the header")?
        .sha256;
    assert_eq!(
        &sha, want,
        "{path} is not the recording the golden was made from"
    );
    let samples: Vec<f32> = hound::WavReader::open(&path)?
        .samples::<i16>()
        .take(usize::try_from(golden.clip.samples)?)
        .map(|s| s.map(|v| f32::from(v) / 32768.0))
        .collect::<Result<_, _>>()?;
    Ok(FakePcm::complete(samples))
}

/// The backend as the engine serves it: pinned in the card's registry, the engine's lane.
fn backend() -> Res<(NativeWhisper, tempfile::TempDir)> {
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
            budget: Budget::default(),
            residence: NativeResidence::Registry {
                registry,
                residency: Residency::Pinned,
                class: Class::Live,
            },
        },
        on_fault,
    )?;
    Ok((whisper, dir))
}

#[test]
#[ignore = "pending wave: a real GPU, the turbo export, the recording and the golden"]
fn alignatt_updates_emit_the_references_tokens_chunk_by_chunk() -> Res {
    let golden = golden()?;
    let pcm = clip(&golden)?;
    let (whisper, _dir) = backend()?;
    let chunk = (golden.settings.min_chunk_size * RATE as f64).round() as u64;
    let total = golden.clip.samples;
    let mut ends: Vec<(u64, bool)> = (1..)
        .map(|k| (k * chunk).min(total))
        .take_while(|end| *end < total)
        .map(|end| (end, false))
        .collect();
    ends.push((total, false));
    ends.push((total, true));
    let mut forced: Vec<u32> = Vec::new();
    let mut last_attend_frame = -200;
    let mut emitted = Vec::new();
    for (end, is_last) in ends {
        let request = AlignAttRequest {
            forced: forced.clone(),
            last_attend_frame,
            is_last,
            frame_threshold: golden.settings.frame_threshold,
            ..AlignAttRequest::default()
        };
        let opts = AsrOptions {
            language: Some(golden.settings.language.clone()),
            beam: 1,
            alignatt: Some(request),
            ..AsrOptions::default()
        };
        let (ctx, _permit) = job_ctx(CancellationToken::new())?;
        let (sink, mut stream) = window_channel(1);
        let windows = vec![WindowSpec {
            index: 0,
            spans: std::iter::once(0..end).collect(),
        }];
        whisper.submit(
            &ctx,
            PcmSource::Host(&pcm),
            &opts,
            Submission { windows, sink },
        )?;
        let result = stream.blocking_recv().ok_or("no answer")??;
        let outcome = result.alignatt.ok_or("no AlignAtt outcome")?;
        if !outcome.tokens.is_empty() {
            emitted.push(Emitted {
                end_s: end as f64 / RATE as f64,
                tokens: outcome.tokens.clone(),
            });
        }
        forced.extend(&outcome.tokens);
        last_attend_frame = outcome.last_attend_frame;
    }
    whisper.shutdown(Duration::from_secs(30))?;
    for (k, (ours, theirs)) in emitted.iter().zip(&golden.updates).enumerate() {
        assert!(
            (ours.end_s - theirs.end_s).abs() < 1e-6 && ours.tokens == theirs.tokens,
            "emission {k}: ours {ours:?}, the reference's {theirs:?}"
        );
    }
    assert_eq!(emitted.len(), golden.updates.len(), "emissions");
    Ok(())
}
