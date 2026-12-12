//! Probe P1 of the GPU VAD plan (`docs/design/v080_gpu_silero_vad_plan.md`, section 6): the
//! CPU port's input gates through the **unchanged** `nlstm_recurrence` (forward direction, one
//! item, its FP16 output), the speech head on the host from that FP16 `h`, against the CPU port.
//! It measures what section 2 reasons: the FP16 output costs more than the 1e-4 bar, which is why
//! the scan runs `nlstm_recurrence_head` instead.
//!
//! A GPU-wave item (never GPU 0), `#[ignore]`d:
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
//!   OT_ENGINE_TEST_MODELS=<dir holding silero_vad_v6.onnx> \
//!   OT_VAD_PROBE_WAVS=<ES2004a.wav>:<IS1009a.wav>:<EN2002a.wav> \
//!   cargo test -p ot-engine-vad --features kernels --lib probe -- --include-ignored --nocapture
//! ```

use std::path::PathBuf;

use cudakit::Options;
use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::lstm::{BiLstm, BiLstmInputs, BiLstmWeights};
use ot_nn::reference::lstm::{GATES as PER_UNIT, LstmShape, Weights as LstmWeights};
use ot_nn::reference::lstm_head::{Head, head_probability};

use super::{
    CONTEXT, FRAME, GATES, HIDDEN, SILERO_V6_FILE, SileroV6, Weights, fill_windows, read_pinned,
};
use crate::frames::VadFrames;
use crate::model::VadModel;
use crate::regions::{RegionParams, regions};

const APP: RegionParams = RegionParams {
    threshold: 0.5,
    neg_threshold: None,
    min_speech_ms: 250,
    min_silence_ms: 2000,
    speech_pad_ms: 400,
};

#[test]
#[ignore = "GPU wave: needs a card (never GPU 0), the weights and OT_VAD_PROBE_WAVS"]
fn p1_the_fp16_output_of_the_unchanged_kernel_against_the_cpu_port() {
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    assert!(
        !visible.trim().is_empty() && visible.split(',').all(|c| c.trim() != "0"),
        "refused: CUDA_VISIBLE_DEVICES={visible:?} must name allowed cards only, never GPU 0"
    );
    let models = PathBuf::from(std::env::var_os("OT_ENGINE_TEST_MODELS").expect("models"));
    let wavs = std::env::var("OT_VAD_PROBE_WAVS").expect("OT_VAD_PROBE_WAVS");
    let file = models.join(SILERO_V6_FILE);
    let weights = read_pinned(&file).expect("weights");
    let runtime = NnRuntime::open(0, Options::default()).expect("card");
    let layer = BiLstm::load(&runtime).expect("nlstm_recurrence");
    // The gates come in with their bias, so the layer's biases are zero; `W_ih` is never read.
    let (zeros_ih, zeros_b) = (vec![0.0; GATES * 8], vec![0.0; GATES]);
    let w_hh = weights.recurrent_rows();
    let direction = LstmWeights {
        w_ih: &zeros_ih,
        w_hh: &w_hh,
        b_ih: &zeros_b,
        b_hh: &zeros_b,
    };
    let device_weights =
        BiLstmWeights::upload(runtime.stream(), 8, HIDDEN, [direction, direction]).expect("upload");
    let head = Head {
        weights: &weights.head,
        bias: weights.head_bias,
    };
    for wav in wavs.split(':') {
        let mut pcm: Vec<f32> = hound::WavReader::open(wav)
            .expect("wav")
            .samples::<i16>()
            .map(|s| f32::from(s.expect("sample")) / 32768.0)
            .collect();
        pcm.resize((pcm.len() / FRAME + 1) * FRAME, 0.0);
        let samples = pcm.len() as u64;
        let steps = pcm.len() / FRAME;
        let cpu = SileroV6::load(&file)
            .expect("CPU port")
            .push(&pcm)
            .expect("CPU scan")
            .to_vec();
        let gates = packed_gates(&weights, &pcm);
        let (fp16, wall) = fp16_head(&runtime, &layer, &device_weights, &gates, head);
        let max = fp16
            .iter()
            .zip(&cpu)
            .map(|(a, b)| (a - b).abs())
            .fold(0.0f32, f32::max);
        let flips = fp16
            .iter()
            .zip(&cpu)
            .filter(|(a, b)| (**a > 0.5) != (**b > 0.5))
            .count();
        let same = regions(&VadFrames::from_parts(fp16, samples, true), &APP)
            == regions(&VadFrames::from_parts(cpu, samples, true), &APP);
        eprintln!(
            "P1 {wav}: {steps} steps, max |dp| {max:.3e}, {flips} flips at 0.5, app regions \
             equal: {same}; both directions {:.1} ms",
            wall.as_secs_f64() * 1e3
        );
    }
}

/// The CPU port's input gates of `pcm` as `[steps, 8H]`: the forward direction's packed columns
/// (`unit · 4 + gate`), the reverse ones zero.
fn packed_gates(weights: &Weights, pcm: &[f32]) -> Vec<f32> {
    let steps = pcm.len() / FRAME;
    let (mut context, mut windows) = ([0.0; CONTEXT], Vec::new());
    fill_windows(&mut context, pcm, &mut windows);
    let mut torch = vec![0.0; steps * GATES];
    weights.input_gates(&windows, &mut torch).expect("gates");
    let mut packed = vec![0.0f32; steps * 2 * GATES];
    for (row, gates) in packed
        .chunks_exact_mut(2 * GATES)
        .zip(torch.chunks_exact(GATES))
    {
        for unit in 0..HIDDEN {
            for gate in 0..PER_UNIT {
                row[unit * PER_UNIT + gate] = gates[gate * HIDDEN + unit];
            }
        }
    }
    packed
}

/// `nlstm_recurrence` (unchanged, forward direction, one item) over `gates`, then the head on
/// the host from its FP16 output; and the wall time of the launch with its download.
fn fp16_head(
    runtime: &NnRuntime,
    layer: &BiLstm,
    weights: &BiLstmWeights,
    gates: &[f32],
    head: Head<'_>,
) -> (Vec<f32>, std::time::Duration) {
    let steps = gates.len() / (2 * GATES);
    let stream = runtime.stream();
    let shape = LstmShape {
        batch: 1,
        steps,
        input: 8,
        hidden: HIDDEN,
    };
    let mut scratch = layer.scratch(runtime, shape).expect("scratch");
    stream
        .memcpy_htod(gates, scratch.gates_mut())
        .expect("gates upload");
    let (x, lens) = (
        stream.alloc_zeros::<u16>(1).expect("x"),
        stream.clone_htod(&[steps as u32]).expect("lens"),
    );
    let mut out = stream.alloc_zeros::<u16>(steps * 2 * HIDDEN).expect("out");
    let inputs = BiLstmInputs {
        weights,
        x: &x.as_view(),
        lens: &lens.as_view(),
    };
    let started = std::time::Instant::now();
    layer
        .recur(runtime, inputs, &mut scratch, &mut out.as_view_mut())
        .expect("recurrence");
    let h16 = stream.clone_dtoh(&out).expect("download");
    let wall = started.elapsed();
    let probs = h16
        .chunks_exact(2 * HIDDEN)
        .map(|row| {
            let h: Vec<f32> = row[..HIDDEN]
                .iter()
                .map(|b| half::f16::from_bits(*b).to_f32())
                .collect();
            head_probability(&h, head)
        })
        .collect();
    (probs, wall)
}
