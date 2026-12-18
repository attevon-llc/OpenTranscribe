//! The wav2vec2 device path against the FP32 host reference and `transformers` on the three
//! baseline-3 clips of `scripts/bench/encoder_oracle/wav2vec2_refs.py real` (
//! per-clip |Δp| ≤ 2e-3, identical label). Needs a GPU of sm_80 or newer, the built `nn` kernel
//! artifacts with the `kernels` feature (without them the load fails with cudakit's typed
//! `AreaTierNotCompiledIn`), and the oracle outside git, so it is ignored by default; it compiles
//! in every build so the default lint leg checks it. An E-n / P-n leg runs it:
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
//! OT_ENCODER_W2V_DIR=<main checkout>/.claude/work/model-parity/encoder-real/gender \
//!     cargo test --locked -p ot-encoder --features kernels --test device_wav2vec2 -- --ignored --nocapture
//! ```
//!
//! Batching has its own byte-for-byte tests, one per head ([`a_batched_gender_clip_has_the_bytes_of_the_clip_alone`],
//! [`a_batched_ctc_clip_has_the_bytes_of_the_clip_alone`]): the same two environment variables,
//! the same command, `-- --ignored`.
//!
//! The CTC model of the English alignment set (`facebook/wav2vec2-base-960h`, `wav2vec2_refs.py
//! real-ctc`) has its own test here, set by `OT_ENCODER_W2V_CTC_DIR`: the device's frame logits
//! against the host reference on the same FP16 weights and against `transformers`.

use std::path::PathBuf;

use ot_encoder::audio::AudioBatch;
use ot_encoder::export::{ExportOptions, export_encoder};
use ot_encoder::families::wav2vec2::DeviceWav2vec2;
use ot_encoder::manifest::WeightDtype;
use ot_encoder::reference::wav2vec2::HostWav2vec2;
use ot_encoder::weights::TensorSource;
use ot_encoder::{AudioBackend, Output};
use ot_nn::kernels::NnRuntime;
use ot_whisper::parity::compare_f32;
use ot_whisper::st::MappedSafetensors;
use serde::Deserialize;

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// Per-clip probability.
const PROB_ABS: f64 = 2e-3;

#[derive(Debug, Deserialize)]
struct RealInputs {
    snapshot: PathBuf,
    clips: Vec<serde_json::Value>,
}

fn scores(output: &Output) -> TestResult<(&[f32], &[f32])> {
    match output {
        Output::Scores { logits, scores, .. } => Ok((logits, scores)),
        Output::Embeddings { .. } | Output::Tokens { .. } | Output::Frames { .. } => {
            Err("not a classifier".into())
        }
    }
}

#[test]
#[ignore = "needs a GPU, --features kernels and OT_ENCODER_W2V_DIR (wav2vec2_refs.py real)"]
fn device_gender_model_matches_the_host_reference_and_pytorch() -> TestResult {
    let dir =
        PathBuf::from(std::env::var_os("OT_ENCODER_W2V_DIR").ok_or("set OT_ENCODER_W2V_DIR")?);
    let inputs: RealInputs =
        serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json"))?)?;
    let oracle = MappedSafetensors::open(&dir.join("activations.safetensors"))?;
    let clips = (0..inputs.clips.len())
        .map(|i| Ok(oracle.f32(&format!("c{i}.samples"))?.1))
        .collect::<TestResult<Vec<_>>>()?;
    let refs: Vec<&[f32]> = clips.iter().map(Vec::as_slice).collect();
    let batch = AudioBatch::new(&refs);

    // The production export (FP16), and the reference on the same rounded weights.
    let options = ExportOptions {
        dtype: WeightDtype::F16,
        repository: None,
        revision: None,
        license: "Apache-2.0".into(),
    };
    let exported = export_encoder(&inputs.snapshot, &options)?;
    let runtime = NnRuntime::open(0, cudakit::Options::default())?;
    let started = std::time::Instant::now();
    let device = DeviceWav2vec2::new(runtime, &exported)?;
    eprintln!("load {:.3} s", started.elapsed().as_secs_f64());
    let started = std::time::Instant::now();
    let on_device = device.run(&batch)?;
    eprintln!(
        "device: {} clips in {:.3} s (first run, plans built)",
        batch.rows(),
        started.elapsed().as_secs_f64()
    );
    let started = std::time::Instant::now();
    device.run(&batch)?;
    eprintln!("device: warm {:.3} s", started.elapsed().as_secs_f64());
    let host = HostWav2vec2::new(&exported)?.run(&batch)?;

    let (dev_logits, dev_scores) = scores(&on_device)?;
    let (host_logits, host_scores) = scores(&host)?;
    let vs_host = compare_f32(dev_scores, host_scores)?;
    let logits_vs_host = compare_f32(dev_logits, host_logits)?;
    eprintln!(
        "device vs host (FP16 weights): max |Δp| {:.3e}, logits rel_l2 {:.3e}",
        vs_host.max_abs, logits_vs_host.rel_l2
    );
    for (i, (d, h)) in dev_scores
        .chunks_exact(2)
        .zip(host_scores.chunks_exact(2))
        .enumerate()
    {
        let want = oracle.f32(&format!("c{i}.scores"))?.1;
        let vs_torch = compare_f32(d, &want)?;
        eprintln!(
            "clip {i}: device p = {d:?}, host p = {h:?}, torch p = {want:?}, |Δp| vs torch {:.3e}",
            vs_torch.max_abs
        );
        assert!(
            vs_torch.max_abs <= PROB_ABS,
            "clip {i}: {}",
            vs_torch.max_abs
        );
        assert_eq!(d[1] > d[0], want[1] > want[0], "clip {i}: label differs");
    }
    assert!(
        vs_host.max_abs <= PROB_ABS,
        "device vs host {}",
        vs_host.max_abs
    );
    Ok(())
}

/// Frame logits of the device against the host reference on the same FP16 weights and against
/// `transformers` (relative L2). Measured 2026-12-06 on GPU 1 (RTX 3080 Ti): 7.95e-3 against
/// both, max |Δ| 0.70 on logits of tens: FP16 activations through twelve layers, the device path's
/// contract (FP16 storage, FP32 accumulation), not a fault of the head. The bound is that times
/// one-and-a-half; the greedy path below is what the aligner feels (2 of 747 frames differ).
const CTC_REL_L2: f64 = 1.2e-2;
/// Frames whose best column differs from `transformers`' (the CTC greedy path), at most.
const CTC_ARGMAX_MISMATCH: f64 = 0.01;

fn argmax_rows(logits: &[f32], width: usize) -> Vec<usize> {
    logits
        .chunks_exact(width)
        .map(|row| {
            row.iter()
                .enumerate()
                .fold(
                    (0, f32::NEG_INFINITY),
                    |b, (i, &v)| if v > b.1 { (i, v) } else { b },
                )
                .0
        })
        .collect()
}

#[test]
#[ignore = "needs a GPU, --features kernels and OT_ENCODER_W2V_CTC_DIR (wav2vec2_refs.py real-ctc)"]
fn device_ctc_model_matches_the_host_reference_and_pytorch() -> TestResult {
    let dir = PathBuf::from(
        std::env::var_os("OT_ENCODER_W2V_CTC_DIR").ok_or("set OT_ENCODER_W2V_CTC_DIR")?,
    );
    let inputs: RealInputs =
        serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json"))?)?;
    let oracle = MappedSafetensors::open(&dir.join("activations.safetensors"))?;
    let clips = (0..inputs.clips.len())
        .map(|i| Ok(oracle.f32(&format!("c{i}.samples"))?.1))
        .collect::<TestResult<Vec<_>>>()?;
    let refs: Vec<&[f32]> = clips.iter().map(Vec::as_slice).collect();
    let batch = AudioBatch::new(&refs);
    let options = ExportOptions {
        dtype: WeightDtype::F16,
        // The set as `ot-engine models pull --set align-en` lays it out, not a Hub cache.
        repository: Some("facebook/wav2vec2-base-960h".into()),
        revision: Some("22aad52d435eb6dbaf354bdad9b0da84ce7d6156".into()),
        license: "Apache-2.0".into(),
    };
    let exported = export_encoder(&inputs.snapshot, &options)?;
    let device = DeviceWav2vec2::new(NnRuntime::open(0, cudakit::Options::default())?, &exported)?;
    device.run(&batch)?;
    let started = std::time::Instant::now();
    let on_device = device.run(&batch)?;
    eprintln!(
        "device: {} clips of 5 s in {:.4} s warm",
        batch.rows(),
        started.elapsed().as_secs_f64()
    );
    let host = HostWav2vec2::new(&exported)?.run(&batch)?;
    let (Output::Frames { vocab, logits: dev }, Output::Frames { logits: hst, .. }) =
        (&on_device, &host)
    else {
        return Err("a CTC model must return frame logits".into());
    };
    let vs_host = compare_f32(dev, hst)?;
    let mut want = Vec::new();
    for i in 0..clips.len() {
        want.extend(oracle.f32(&format!("c{i}.logits"))?.1);
    }
    let vs_torch = compare_f32(dev, &want)?;
    let (ours, theirs) = (argmax_rows(dev, *vocab), argmax_rows(&want, *vocab));
    let mismatch = ours.iter().zip(&theirs).filter(|(a, b)| a != b).count() as f64
        / theirs.len().max(1) as f64;
    eprintln!(
        "device vs host rel_l2 {:.3e}; vs torch rel_l2 {:.3e}, max_abs {:.3e}; argmax mismatch {:.4}",
        vs_host.rel_l2, vs_torch.rel_l2, vs_torch.max_abs, mismatch
    );
    assert_eq!(ours.len(), theirs.len());
    assert!(vs_host.rel_l2 <= CTC_REL_L2, "vs host {}", vs_host.rel_l2);
    assert!(
        vs_torch.rel_l2 <= CTC_REL_L2,
        "vs torch {}",
        vs_torch.rel_l2
    );
    assert!(
        mismatch <= CTC_ARGMAX_MISMATCH,
        "argmax mismatch {mismatch}"
    );
    Ok(())
}

/// Crops of `source` (one oracle clip) of the given lengths in samples, each cut at a different
/// offset so no two share their samples; the cycled source stands in where it is too short.
fn crops(source: &[f32], lengths: &[usize]) -> Vec<Vec<f32>> {
    lengths
        .iter()
        .enumerate()
        .map(|(i, &len)| {
            source
                .iter()
                .copied()
                .cycle()
                .skip(i * 997)
                .take(len)
                .collect()
        })
        .collect()
}

/// Clip lengths that make several passes: three clips of one 3 s bucket (a pass of 2 and a pass
/// of 1), two of the 8 s bucket (a pass of 2), one of the 1 s bucket and one of the 20 s bucket.
const BATCH_LENGTHS: [usize; 7] = [40_000, 47_000, 33_000, 100_000, 128_000, 9_000, 310_000];

fn bits(values: &[f32]) -> Vec<u32> {
    values.iter().map(|v| v.to_bits()).collect()
}

#[test]
#[ignore = "needs a GPU, --features kernels and OT_ENCODER_W2V_DIR (wav2vec2_refs.py real)"]
fn a_batched_gender_clip_has_the_bytes_of_the_clip_alone() -> TestResult {
    let dir =
        PathBuf::from(std::env::var_os("OT_ENCODER_W2V_DIR").ok_or("set OT_ENCODER_W2V_DIR")?);
    let inputs: RealInputs =
        serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json"))?)?;
    let oracle = MappedSafetensors::open(&dir.join("activations.safetensors"))?;
    let clips = crops(&oracle.f32("c0.samples")?.1, &BATCH_LENGTHS);
    let refs: Vec<&[f32]> = clips.iter().map(Vec::as_slice).collect();
    let options = ExportOptions {
        dtype: WeightDtype::F16,
        repository: None,
        revision: None,
        license: "Apache-2.0".into(),
    };
    let exported = export_encoder(&inputs.snapshot, &options)?;
    let device = DeviceWav2vec2::new(NnRuntime::open(0, cudakit::Options::default())?, &exported)?;
    let together = device.run(&AudioBatch::new(&refs))?;
    let (together_logits, together_scores) = scores(&together)?;
    for (row, clip) in refs.iter().enumerate() {
        let alone = device.run(&AudioBatch::new(&[clip]))?;
        let (logits, probs) = scores(&alone)?;
        assert_eq!(
            bits(logits),
            bits(&together_logits[row * 2..row * 2 + 2]),
            "clip {row} ({} samples): logits differ in a batch",
            clip.len()
        );
        assert_eq!(
            bits(probs),
            bits(&together_scores[row * 2..row * 2 + 2]),
            "clip {row}: scores differ in a batch"
        );
    }
    // A second batch in another order replays the recorded graphs and still agrees.
    let order = [6, 5, 4, 3, 2, 1, 0];
    let shuffled: Vec<&[f32]> = order.iter().map(|&i| refs[i]).collect();
    let again = device.run(&AudioBatch::new(&shuffled))?;
    let (again_logits, _) = scores(&again)?;
    for (slot, &row) in order.iter().enumerate() {
        assert_eq!(
            bits(&again_logits[slot * 2..slot * 2 + 2]),
            bits(&together_logits[row * 2..row * 2 + 2]),
            "clip {row}: logits differ after reordering"
        );
    }
    Ok(())
}

#[test]
#[ignore = "needs a GPU, --features kernels and OT_ENCODER_W2V_CTC_DIR (wav2vec2_refs.py real-ctc)"]
fn a_batched_ctc_clip_has_the_bytes_of_the_clip_alone() -> TestResult {
    let dir = PathBuf::from(
        std::env::var_os("OT_ENCODER_W2V_CTC_DIR").ok_or("set OT_ENCODER_W2V_CTC_DIR")?,
    );
    let inputs: RealInputs =
        serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json"))?)?;
    let oracle = MappedSafetensors::open(&dir.join("activations.safetensors"))?;
    let clips = crops(&oracle.f32("c0.samples")?.1, &BATCH_LENGTHS);
    let refs: Vec<&[f32]> = clips.iter().map(Vec::as_slice).collect();
    let options = ExportOptions {
        dtype: WeightDtype::F16,
        repository: Some("facebook/wav2vec2-base-960h".into()),
        revision: Some("22aad52d435eb6dbaf354bdad9b0da84ce7d6156".into()),
        license: "Apache-2.0".into(),
    };
    let exported = export_encoder(&inputs.snapshot, &options)?;
    let audio = exported
        .manifest()
        .audio
        .clone()
        .ok_or("the CTC model has no front end")?;
    let device = DeviceWav2vec2::new(NnRuntime::open(0, cudakit::Options::default())?, &exported)?;
    let Output::Frames { vocab, logits } = device.run(&AudioBatch::new(&refs))? else {
        return Err("a CTC model must return frame logits".into());
    };
    let mut start = 0;
    for (row, clip) in refs.iter().enumerate() {
        let frames = audio.frames(clip.len());
        let Output::Frames { logits: alone, .. } = device.run(&AudioBatch::new(&[clip]))? else {
            return Err("a CTC model must return frame logits".into());
        };
        assert_eq!(alone.len(), frames * vocab, "clip {row}: frame count");
        assert_eq!(
            bits(&alone),
            bits(&logits[start..start + frames * vocab]),
            "clip {row} ({} samples): frame logits differ in a batch",
            clip.len()
        );
        start += frames * vocab;
    }
    assert_eq!(start, logits.len());
    Ok(())
}
