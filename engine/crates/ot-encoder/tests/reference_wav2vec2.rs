//! The wav2vec2 FP32 host reference and the native CPU backend against `transformers` 5.10.4 FP32 on real audio
//! (`scripts/bench/encoder_oracle/wav2vec2_refs.py`), stage by stage.
//!
//! - A seeded tiny `Wav2Vec2ForSequenceClassification` and a seeded tiny `Wav2Vec2ForCTC`
//!   (`tests/fixtures/tiny-wav2vec2`, `w2v-cls` and `w2v-ctc`), exported by the real exporter at
//!   FP32, on two slices of the repository's in-house
//!   `backend/tests/fixtures/media/sample_short.wav` (read here, not copied into the fixture).
//! - The pinned gender model, and the English alignment set's CTC model
//!   (`facebook/wav2vec2-base-960h`, `OT_ENCODER_W2V_CTC_DIR`, `wav2vec2_refs.py real-ctc`), on
//!   three 5 s baseline-3 clips, outside git and ignored by default:
//!
//! ```text
//! OT_ENCODER_W2V_DIR=<main checkout>/.claude/work/model-parity/encoder-real/gender \
//!     cargo test --locked -p ot-encoder --test reference_wav2vec2 -- --ignored
//! ```

use std::path::{Path, PathBuf};
use std::sync::Arc;

use ot_encoder::Output;
use ot_encoder::audio::AudioBatch;
use ot_encoder::cpu::{Compute, Cpu};
use ot_encoder::export::{ExportOptions, describe_encoder, export_encoder};
use ot_encoder::families::wav2vec2::{device_bytes, padded_kernel, plan, scratch_lens};
use ot_encoder::head::Head;
use ot_encoder::layout::w2v;
use ot_encoder::manifest::WeightDtype;
use ot_encoder::reference::Stages;
use ot_encoder::reference::wav2vec2::HostWav2vec2;
use ot_encoder::weights::TensorSource;
use ot_whisper::layout::conv_tap_major;
use ot_whisper::parity::compare_f32;
use ot_whisper::st::MappedSafetensors;
use serde::Deserialize;
use sha2::{Digest, Sha256};

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

/// The logits (relative L2), the agreed bound. Measured 2026-12-05: 6.7e-8 on the
/// real model, 6.5e-8 on the tiny one.
const REL_L2: f64 = 1e-5;
/// Every intermediate stage: the measured worst case times two. The real
/// model's middle layers drift furthest from PyTorch's FP32 summation order, 8.7e-6 at
/// `c1.layer8` (the ES2004a clip), the convolutions 2.4e-6, the tiny model 4.1e-7; skipping the
/// normalisation measures 7.6e-3 at the first convolution.
const STAGE_REL_L2: f64 = 2e-5;
/// The CPU backend's per-stage bound: `f32` accumulation over the convolutions' long sums and
/// the twelve layers instead of `f64` (the stages measure far below it; a logic fault gives
/// order one).
const CPU_STAGE_REL_L2: f64 = 5e-5;
/// Per-clip probability, plan section 3.1 row 6.
const PROB_ABS: f64 = 2e-3;

/// The bounds of one comparison: every stage, and the final logits (relative L2).
#[derive(Debug, Clone, Copy)]
struct Bounds {
    stage: f64,
    logits: f64,
}

impl Bounds {
    /// These bounds on `run`: the CPU backend's stages take [`CPU_STAGE_REL_L2`] where it is the
    /// wider bound; the logits keep theirs.
    fn on(self, run: Run<'_>) -> Self {
        match run {
            Some(_) => Self {
                stage: self.stage.max(CPU_STAGE_REL_L2),
                ..self
            },
            None => self,
        }
    }
}

/// The classifiers' bounds.
const CLASSIFIER: Bounds = Bounds {
    stage: STAGE_REL_L2,
    logits: REL_L2,
};

/// `facebook/wav2vec2-base-960h`: measured 2026-12-06 on the three clips, every stage up
/// to `layer10` within 2.7e-6, then `layer11` at 6.2e-5 to 8.3e-5 (max_abs 3.4e-4: its output is
/// small beside the error PyTorch's summation order leaves) and the frame logits at 2.6e-5 to
/// 3.4e-5 (max_abs 4.0e-3 on logits of tens); the bounds are those times two-and-a-half. The
/// aligner reads `log_softmax` of these logits, where 4e-3 does not move a path.
const CTC_REAL: Bounds = Bounds {
    stage: 2e-4,
    logits: 8e-5,
};

/// The reference (`None`) or the CPU backend (a pool of three threads).
type Run<'a> = Option<&'a Cpu>;

fn build(src: &ot_encoder::export::Exported, run: Run<'_>) -> TestResult<HostWav2vec2> {
    Ok(match run {
        Some(cpu) => cpu.audio(src)?,
        None => HostWav2vec2::new(src)?,
    })
}

fn crate_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

fn check_manifest(root: &Path, listing: &Path) -> TestResult {
    for line in std::fs::read_to_string(listing)?.lines() {
        let (sha, path) = line.split_once("  ").ok_or("malformed manifest line")?;
        let got: String = Sha256::digest(std::fs::read(root.join(path))?)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        if got != sha {
            return Err(format!("{path}: sha256 {got}, the manifest says {sha}").into());
        }
    }
    Ok(())
}

fn check(what: &str, ours: &[f32], want: &[f32], bound: f64) -> TestResult {
    let agreement = compare_f32(ours, want)?;
    eprintln!(
        "{what:>16}: rel_l2 {:.3e}, max_abs {:.3e}",
        agreement.rel_l2, agreement.max_abs
    );
    if agreement.rel_l2 > bound {
        return Err(format!("{what}: relative L2 {:.3e} > {bound:e}", agreement.rel_l2).into());
    }
    Ok(())
}

/// Every recorded stage, then the logits and probabilities, against the oracle.
fn compare(
    run: Run<'_>,
    (stages, output): (&Stages, &Output),
    oracle: &MappedSafetensors,
    bounds: Bounds,
) -> TestResult {
    let bounds = bounds.on(run);
    for (stage, ours) in stages {
        check(stage, ours, &oracle.f32(stage)?.1, bounds.stage)?;
    }
    if let Output::Frames { logits, .. } = output {
        // A CTC head: every clip's `[frames, vocab]` logits, concatenated in clip order.
        let mut want = Vec::new();
        for row in 0.. {
            match oracle.f32(&format!("c{row}.logits")) {
                Ok((_, v)) => want.extend(v),
                Err(_) => break,
            }
        }
        return check("frame logits", logits, &want, bounds.logits);
    }
    let Output::Scores { logits, scores, .. } = output else {
        return Err("not a classifier".into());
    };
    let rows = logits.len() / 2;
    for row in 0..rows {
        let span = row * 2..(row + 1) * 2;
        check(
            &format!("c{row}.logits"),
            &logits[span.clone()],
            &oracle.f32(&format!("c{row}.logits"))?.1,
            bounds.logits,
        )?;
        let want = oracle.f32(&format!("c{row}.scores"))?.1;
        let agreement = compare_f32(&scores[span], &want)?;
        eprintln!(
            "{:>16}: max |Δp| {:.3e}",
            format!("c{row}.scores"),
            agreement.max_abs
        );
        assert!(
            agreement.max_abs <= PROB_ABS,
            "c{row}: |Δp| {}",
            agreement.max_abs
        );
    }
    Ok(())
}

#[derive(Debug, Deserialize)]
struct TinyClip {
    start: u32,
    samples: usize,
}

#[derive(Debug, Deserialize)]
struct TinyInputs {
    wav: String,
    clips: Vec<TinyClip>,
}

fn tiny_dir() -> PathBuf {
    crate_dir().join("tests/fixtures/tiny-wav2vec2")
}

/// `samples` of a 16 kHz mono s16 WAV from `start`, as ffmpeg's `f32le` gives them.
fn read_wav(path: &Path, start: u32, samples: usize) -> TestResult<Vec<f32>> {
    let mut reader = hound::WavReader::open(path)?;
    reader.seek(start)?;
    let clip = reader
        .samples::<i16>()
        .take(samples)
        .map(|s| s.map(|v| f32::from(v) / 32768.0))
        .collect::<Result<Vec<f32>, _>>()?;
    if clip.len() != samples {
        return Err(format!("{}: {} samples at {start}", path.display(), clip.len()).into());
    }
    Ok(clip)
}

fn tiny_options() -> ExportOptions {
    ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some("ot-encoder-fixtures/w2v-cls".into()),
        revision: Some("wav2vec2_refs.py".into()),
        license: "Apache-2.0".into(),
    }
}

#[test]
fn tiny_fixtures_match_their_manifest() -> TestResult {
    check_manifest(&tiny_dir(), &tiny_dir().join("MANIFEST.sha256"))
}

#[test]
fn tiny_wav2vec2_matches_transformers_at_every_stage() -> TestResult {
    let cpu = Cpu::new(Arc::new(Compute::new(3)?));
    tiny_matches_transformers(None)?;
    tiny_matches_transformers(Some(&cpu))
}

fn tiny_matches_transformers(run: Run<'_>) -> TestResult {
    let dir = tiny_dir().join("w2v-cls");
    let exported = export_encoder(&dir, &tiny_options())?;
    let host = build(&exported, run)?;
    let inputs: TinyInputs =
        serde_json::from_str(&std::fs::read_to_string(dir.join("oracle/inputs.json"))?)?;
    let wav = crate_dir().join("../../..").join(&inputs.wav);
    let clips = inputs
        .clips
        .iter()
        .map(|c| read_wav(&wav, c.start, c.samples))
        .collect::<TestResult<Vec<_>>>()?;
    let refs: Vec<&[f32]> = clips.iter().map(Vec::as_slice).collect();
    let oracle = MappedSafetensors::open(&dir.join("oracle/activations.safetensors"))?;
    let mut stages = Stages::new();
    let output = host.run_with_stages(&AudioBatch::new(&refs), Some(&mut stages))?;
    // input, 3 convolutions, proj, enc_in, 2 layers, pooled: 9 per clip
    assert_eq!(stages.len(), 2 * 9, "{:?}", stages.keys());
    compare(run, (&stages, &output), &oracle, CLASSIFIER)
}

#[test]
fn tiny_wav2vec2_ctc_matches_transformers_at_every_stage() -> TestResult {
    let cpu = Cpu::new(Arc::new(Compute::new(3)?));
    tiny_ctc_matches_transformers(None)?;
    tiny_ctc_matches_transformers(Some(&cpu))
}

fn tiny_ctc_matches_transformers(run: Run<'_>) -> TestResult {
    let model = tiny_dir().join("w2v-ctc");
    let exported = export_encoder(&model, &tiny_options())?;
    let Head::Ctc { vocab, blank } = &exported.manifest().head else {
        return Err(format!("exported head {:?}", exported.manifest().head).into());
    };
    assert_eq!(
        (vocab.join(" "), *blank),
        ("<pad> | A E H L O '".to_string(), 0)
    );
    let host = build(&exported, run)?;
    let inputs: TinyInputs =
        serde_json::from_str(&std::fs::read_to_string(model.join("oracle/inputs.json"))?)?;
    let wav = crate_dir().join("../../..").join(&inputs.wav);
    let clips = inputs
        .clips
        .iter()
        .map(|c| read_wav(&wav, c.start, c.samples))
        .collect::<TestResult<Vec<_>>>()?;
    let refs: Vec<&[f32]> = clips.iter().map(Vec::as_slice).collect();
    let oracle = MappedSafetensors::open(&model.join("oracle/activations.safetensors"))?;
    let mut stages = Stages::new();
    let output = host.run_with_stages(&AudioBatch::new(&refs), Some(&mut stages))?;
    // input, 3 convolutions, proj, enc_in, 2 layers, logits: 9 per clip
    assert_eq!(stages.len(), 2 * 9, "{:?}", stages.keys());
    let Output::Frames {
        vocab: width,
        logits,
    } = &output
    else {
        return Err("a CTC model must return frame logits".into());
    };
    let frames: usize = clips
        .iter()
        .map(|c| {
            exported
                .manifest()
                .audio
                .as_ref()
                .map_or(0, |a| a.frames(c.len()))
        })
        .sum();
    assert_eq!((*width, logits.len()), (8, frames * 8));
    compare(run, (&stages, &output), &oracle, CLASSIFIER)
}

/// What the engine leases before an alignment model loads (ALIGN-VRAM) comes from the JSON
/// files alone: the description is the export's manifest without its tensors, and the device
/// bytes cover every exported tensor at two bytes a value (the first convolution padded to
/// `padded_kernel` taps, as the upload pads it) plus the scratch of the longest clip.
#[test]
fn the_description_and_device_bytes_match_the_export() -> TestResult {
    for name in ["w2v-cls", "w2v-ctc"] {
        let dir = tiny_dir().join(name);
        let opts = ExportOptions {
            dtype: WeightDtype::F16,
            ..tiny_options()
        };
        let described = describe_encoder(&dir, &opts)?;
        let mut exported = export_encoder(&dir, &opts)?.manifest().clone();
        let audio = exported.audio.clone().ok_or("no audio dims")?;
        let k = audio.conv[0].kernel;
        let weights: usize = exported
            .tensors
            .iter()
            .map(|(n, t)| {
                let count: usize = t.shape.iter().product();
                if *n == w2v::conv_w(0) {
                    count / k * padded_kernel(k)
                } else {
                    count
                }
            })
            .sum();
        // One scratch serves every pass shape: the largest of each buffer over every `class`
        // clips of a bucket, and the length and pooled buffers are sized for the largest class.
        let buckets = plan::buckets(audio.sampling_rate as usize, exported.max_seq_length);
        let mut most = [0usize; 4];
        for key in plan::keys(&buckets) {
            let one = scratch_lens(&exported, &audio, key.bucket);
            for (m, n) in most.iter_mut().zip(one) {
                *m = (*m).max(key.class * n);
            }
        }
        let [wave, wide, mid, x] = most;
        let top = *plan::CLASSES.last().ok_or("no classes")?;
        let pooled = match &exported.head {
            Head::MeanClassify { proj, .. } => top * proj,
            _ => 0,
        };
        let halves: usize = [wave, wide, mid, mid, x, x]
            .iter()
            .map(|n| (*n).max(1))
            .sum();
        // Halves of the weights and the scratch, two u32 length buffers of `top`, f32 pooled.
        let want = 2 * (weights + halves) + 2 * 4 * top + 4 * pooled.max(1);
        assert_eq!(device_bytes(&described)?, want as u64, "{name}");
        assert!(
            !exported.tensors.is_empty(),
            "{name}: the export has tensors"
        );
        assert!(described.tensors.is_empty(), "{name}: no tensors described");
        exported.tensors.clear();
        assert_eq!(described, exported, "{name}");
    }
    Ok(())
}

#[test]
fn the_folded_positional_weight_is_pytorchs() -> TestResult {
    let model = tiny_dir().join("w2v-cls");
    let exported = export_encoder(&model, &tiny_options())?;
    let oracle = MappedSafetensors::open(&model.join("oracle/activations.safetensors"))?;
    let (shape, weight) = oracle.f32("pos_conv_weight")?;
    let [d, cg, k] = shape[..] else {
        return Err(format!("pos_conv_weight shape {shape:?}").into());
    };
    let want = conv_tap_major(&weight, d, cg, k);
    check(
        "pos_conv_weight",
        &exported.tensor_f32(w2v::POS_CONV_W)?,
        &want,
        1e-6,
    )
}

#[derive(Debug, Deserialize)]
struct RealInputs {
    snapshot: PathBuf,
    clips: Vec<serde_json::Value>,
}

#[test]
#[ignore = "needs OT_ENCODER_W2V_DIR and the gender model cache (scripts/bench/encoder_oracle/wav2vec2_refs.py real)"]
fn gender_model_matches_the_speaker_attribute_service() -> TestResult {
    let dir = PathBuf::from(
        std::env::var_os("OT_ENCODER_W2V_DIR")
            .ok_or("set OT_ENCODER_W2V_DIR to the wav2vec2_refs.py real output")?,
    );
    check_manifest(
        &dir,
        &crate_dir().join("tests/fixtures/real-wav2vec2/MANIFEST.sha256"),
    )?;
    let inputs: RealInputs =
        serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json"))?)?;
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: None,
        revision: None,
        license: "Apache-2.0".into(),
    };
    let exported = export_encoder(&inputs.snapshot, &options)?;
    let cpu = Cpu::new(Arc::new(Compute::new(4)?));
    for run in [None, Some(&cpu)] {
        gender_matches_the_service(&dir, &exported, run, inputs.clips.len())?;
    }
    Ok(())
}

fn gender_matches_the_service(
    dir: &Path,
    exported: &ot_encoder::export::Exported,
    run: Run<'_>,
    clips: usize,
) -> TestResult {
    let host = build(exported, run)?;
    let oracle = MappedSafetensors::open(&dir.join("activations.safetensors"))?;
    let clips = (0..clips)
        .map(|i| Ok(oracle.f32(&format!("c{i}.samples"))?.1))
        .collect::<TestResult<Vec<_>>>()?;
    let refs: Vec<&[f32]> = clips.iter().map(Vec::as_slice).collect();
    let mut stages = Stages::new();
    let output = host.run_with_stages(&AudioBatch::new(&refs), Some(&mut stages))?;
    compare(run, (&stages, &output), &oracle, CLASSIFIER)?;
    // Identical label per clip.
    let Output::Scores { scores, .. } = &output else {
        return Err("not a classifier".into());
    };
    for (i, row) in scores.chunks_exact(2).enumerate() {
        let want = oracle.f32(&format!("c{i}.scores"))?.1;
        assert_eq!(
            row[1] > row[0],
            want[1] > want[0],
            "clip {i}: label differs"
        );
    }
    Ok(())
}

#[test]
#[ignore = "needs OT_ENCODER_W2V_CTC_DIR and the align-en set (scripts/bench/encoder_oracle/wav2vec2_refs.py real-ctc)"]
fn ctc_model_matches_transformers() -> TestResult {
    let dir = PathBuf::from(
        std::env::var_os("OT_ENCODER_W2V_CTC_DIR")
            .ok_or("set OT_ENCODER_W2V_CTC_DIR to the wav2vec2_refs.py real-ctc output")?,
    );
    check_manifest(
        &dir,
        &crate_dir().join("tests/fixtures/real-wav2vec2/align-en.sha256"),
    )?;
    let inputs: RealInputs =
        serde_json::from_str(&std::fs::read_to_string(dir.join("inputs.json"))?)?;
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        // The set as `ot-engine models pull --set align-en` lays it out, not a Hub cache.
        repository: Some("facebook/wav2vec2-base-960h".into()),
        revision: Some("22aad52d435eb6dbaf354bdad9b0da84ce7d6156".into()),
        license: "Apache-2.0".into(),
    };
    let exported = export_encoder(&inputs.snapshot, &options)?;
    let oracle = MappedSafetensors::open(&dir.join("activations.safetensors"))?;
    let clips = (0..inputs.clips.len())
        .map(|i| Ok(oracle.f32(&format!("c{i}.samples"))?.1))
        .collect::<TestResult<Vec<_>>>()?;
    let refs: Vec<&[f32]> = clips.iter().map(Vec::as_slice).collect();
    let cpu = Cpu::new(Arc::new(Compute::new(4)?));
    for run in [None, Some(&cpu)] {
        let host = build(&exported, run)?;
        let mut stages = Stages::new();
        let output = host.run_with_stages(&AudioBatch::new(&refs), Some(&mut stages))?;
        compare(run, (&stages, &output), &oracle, CTC_REAL)?;
    }
    Ok(())
}
