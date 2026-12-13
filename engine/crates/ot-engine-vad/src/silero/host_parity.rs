//! The GPU scan's arithmetic on the host, on the real weights: the dense encoder products, then
//! `nlstm_recurrence_head`'s reference (FP32 head over the FP32 hidden vector), against
//! faster-whisper 1.2.1's own probabilities; and the same with the head read from the FP16 hidden
//! output `nlstm_recurrence` writes, which is what the GPU path would have been without the K1
//! kernel change (`docs/design/v080_gpu_silero_vad_plan.md`, section 2).
//!
//! Needs the weights, so the tests are `#[ignore]`d (CPU only):
//!
//! ```text
//! OT_ENGINE_TEST_MODELS=<dir holding silero_vad_v6.onnx> \
//!   cargo test -p ot-engine-vad --lib host_parity -- --include-ignored --nocapture
//! ```
//!
//! `OT_VAD_LONG_WAV=<16 kHz mono 16-bit WAV>` adds a long recording (an AMI meeting), judged
//! against the CPU port, which meets faster-whisper's probabilities within 1e-4 on the baseline
//! recordings (`mp.silero-vad.*`).

use std::path::PathBuf;

use ot_nn::reference::lstm_head::{Head, State, head_probability, recurrence_head};

use super::{CONTEXT, FRAME, HIDDEN, SILERO_V6_FILE, SileroV6, Weights, fill_windows, read_pinned};
use crate::frames::VadFrames;
use crate::model::VadModel;
use crate::regions::{RegionParams, regions};

/// The VAD's parity bar: every probability within this of the oracle's.
const BAR: f32 = 1e-4;

fn weights() -> Weights {
    let dir = std::env::var_os("OT_ENGINE_TEST_MODELS").expect("OT_ENGINE_TEST_MODELS must be set");
    read_pinned(&PathBuf::from(dir).join(SILERO_V6_FILE)).expect("the pinned Silero file loads")
}

fn read_wav(path: &std::path::Path) -> Vec<f32> {
    hound::WavReader::open(path)
        .expect("the WAV opens")
        .samples::<i16>()
        .map(|s| f32::from(s.expect("a sample")) / 32768.0)
        .collect()
}

/// The recording padded as `VadScan` pads it: the partial last frame completed with zeros, or one
/// zero frame more when it ends on a frame boundary.
fn padded(mut audio: Vec<f32>) -> Vec<f32> {
    let frames = audio.len() / FRAME + 1;
    audio.resize(frames * FRAME, 0.0);
    audio
}

/// The GPU path's probabilities on the host: FP32 head, and head over FP16-rounded `h`.
fn gpu_path(weights: &Weights, pcm: &[f32]) -> (Vec<f32>, Vec<f32>) {
    let dense = weights.dense();
    let (mut context, mut windows) = ([0.0; CONTEXT], Vec::new());
    fill_windows(&mut context, pcm, &mut windows);
    let stft = weights.stft.magnitude(&windows).expect("the STFT");
    let rows = pcm.len() / FRAME;
    let gates = dense.input_gates_host(&stft, rows);
    let head = Head {
        weights: &dense.head,
        bias: dense.head_bias,
    };
    let run = recurrence_head(&gates, &dense.recurrent, head, &State::zeros(HIDDEN));
    let fp16 = run
        .hidden
        .chunks_exact(HIDDEN)
        .map(|h| {
            let rounded: Vec<f32> = h.iter().map(|v| half::f16::from_f32(*v).to_f32()).collect();
            head_probability(&rounded, head)
        })
        .collect();
    (run.probs, fp16)
}

fn worst(a: &[f32], b: &[f32]) -> f32 {
    assert_eq!(a.len(), b.len());
    a.iter()
        .zip(b)
        .map(|(x, y)| (x - y).abs())
        .fold(0.0f32, f32::max)
}

fn flips(a: &[f32], b: &[f32]) -> usize {
    a.iter()
        .zip(b)
        .filter(|(x, y)| (**x > 0.5) != (**y > 0.5))
        .count()
}

#[test]
#[ignore = "needs silero_vad_v6.onnx in OT_ENGINE_TEST_MODELS (CPU only)"]
fn the_gpu_paths_arithmetic_meets_faster_whisper_and_the_fp16_hidden_does_not() {
    let w = weights();
    let fixture: serde_json::Value = serde_json::from_str(include_str!(
        "../../tests/fixtures/silero_v6_sample_short.json"
    ))
    .expect("the fixture parses");
    let oracle: Vec<f32> = fixture["probs"]
        .as_array()
        .expect("probs")
        .iter()
        .map(|v| v.as_f64().expect("a probability") as f32)
        .collect();
    let samples = fixture["audio_samples"].as_u64().expect("audio_samples");
    let wav = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../../backend/tests/fixtures/media/sample_short.wav");
    let (fp32, fp16) = gpu_path(&w, &padded(read_wav(&wav)));
    let (d32, d16) = (worst(&fp32, &oracle), worst(&fp16, &oracle));
    eprintln!(
        "sample_short ({} frames) against faster-whisper: FP32 head max |dp| {d32:.3e}, FP16 \
         hidden {d16:.3e}; 0.5 flips {} and {}",
        oracle.len(),
        flips(&fp32, &oracle),
        flips(&fp16, &oracle)
    );
    assert!(d32 <= BAR, "the FP32 head is {d32} from faster-whisper");
    let frames = VadFrames::from_parts(fp32, samples, true);
    for case in fixture["cases"].as_array().expect("cases") {
        let p = &case["params"];
        let params = RegionParams {
            threshold: p["threshold"].as_f64().expect("threshold") as f32,
            neg_threshold: p["neg_threshold"].as_f64().map(|v| v as f32),
            min_speech_ms: p["min_speech_ms"].as_u64().expect("min_speech_ms") as u32,
            min_silence_ms: p["min_silence_ms"].as_u64().expect("min_silence_ms") as u32,
            speech_pad_ms: p["speech_pad_ms"].as_u64().expect("speech_pad_ms") as u32,
        };
        let want: Vec<_> = case["regions"]
            .as_array()
            .expect("regions")
            .iter()
            .map(|r| r[0].as_u64().expect("start")..r[1].as_u64().expect("end"))
            .collect();
        assert_eq!(regions(&frames, &params), want, "regions for {params:?}");
    }
    assert!(
        d16 > d32,
        "the FP16 hidden ({d16}) is no worse than the FP32 head ({d32})"
    );
}

#[test]
#[ignore = "needs silero_vad_v6.onnx in OT_ENGINE_TEST_MODELS and OT_VAD_LONG_WAV (CPU only)"]
fn on_a_long_recording_the_fp32_head_meets_the_bar_and_the_fp16_hidden_misses_it() {
    let Some(wav) = std::env::var_os("OT_VAD_LONG_WAV") else {
        eprintln!("skipped: set OT_VAD_LONG_WAV to a 16 kHz mono 16-bit WAV");
        return;
    };
    let w = weights();
    let pcm = padded(read_wav(&PathBuf::from(wav)));
    let dir = std::env::var_os("OT_ENGINE_TEST_MODELS").expect("OT_ENGINE_TEST_MODELS");
    let mut cpu = SileroV6::load(&PathBuf::from(dir).join(SILERO_V6_FILE)).expect("CPU port");
    let reference = cpu.push(&pcm).expect("the CPU scan").to_vec();
    let (fp32, fp16) = gpu_path(&w, &pcm);
    let (d32, d16) = (worst(&fp32, &reference), worst(&fp16, &reference));
    eprintln!(
        "{} frames against the CPU port: FP32 head max |dp| {d32:.3e} ({} flips), FP16 hidden \
         {d16:.3e} ({} flips)",
        reference.len(),
        flips(&fp32, &reference),
        flips(&fp16, &reference)
    );
    assert!(d32 <= BAR, "the FP32 head is {d32} from the CPU port");
    assert!(d16 > BAR, "the FP16 hidden stays within the bar ({d16})");
}
