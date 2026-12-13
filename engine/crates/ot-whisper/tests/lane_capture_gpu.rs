//! A greedy window that captures its decode on the CUDA lane (`wdec_cross_pv` writing the
//! alignment heads of a decoding row flagged `CAPTURE`), on the synthetic Whisper of O-synth-T.
//!
//! - The decode is bit-identical with and without the capture: the flag only adds stores.
//! - A lane of width 5 (a group's first row captures into the group's own capture row, the
//!   step's capture stride `W`) gives the width-1 lane's decode and capture bit for bit.
//! - The capture holds every fed position, each line a probability distribution over the frames.
//! - Each line's most attended frame is the FP32 host reference's on the same tokens but for a
//!   few near-ties: the device's cross K/V carries FP16 noise (`tests/cuda_lane_gpu.rs`), and the
//!   synthetic model's attention is nearly one-hot, so a structural fault (a wrong position, row
//!   or head) moves most lines.
//!
//! GPU only, under the guard of `tests/gpu` (`OT_WHISPER_REQUIRE_GPU=1`, never GPU 0):
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_WHISPER_REQUIRE_GPU=1 \
//!     cargo test -p ot-whisper --features kernels --test lane_capture_gpu -- --nocapture

mod common;
mod gpu;

use std::sync::Arc;

use common::{Loaded, TestResult, features, greedy_oracle, loaded, logit_rules};
use ot_whisper::align::HeadAttention;
use ot_whisper::cuda::{CudaLane, DeviceModel, StepLaunch};
use ot_whisper::lane::{LaneConfig, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane};
use ot_whisper::reference::search::{Strategy, WindowResult, WindowSearch};
use ot_whisper::search::step_limit;

/// The largest share of captured lines whose most attended frame differs from the FP32 host
/// reference's. Measured 2026-12-08 on an RTX A6000 (sm_86): 26 of 510 lines (5.098 %), the same
/// count in 3 runs, every earlier assertion holding (the capturing decode bit-identical to the
/// plain one, every line summing to 1). The share is deterministic: FP16 cross-attention K/V
/// near-ties on this nearly one-hot synthetic model. The bound is that measurement plus a margin
/// of 0.9 points; an RTX 3080 Ti (also sm_86) should give the same count.
const ARGMAX_DIFFERING: f64 = 0.06;

/// How far a captured line's sum may be from 1: 1500 FP16 probabilities.
const SUM_SLACK: f32 = 1e-2;

type Input = (Arc<[f32]>, Vec<u32>);

fn search(loaded: &Loaded) -> TestResult<WindowSearch> {
    Ok(WindowSearch {
        rules: logit_rules(&loaded.weights)?,
        strategy: Strategy::Beam {
            width: 1,
            patience: 1.0,
        },
        length_penalty: 1.0,
        max_new_tokens: Some(80),
        max_initial_timestamp_index: 50,
        num_hypotheses: 1,
        detect_language: false,
    })
}

fn shape(loaded: &Loaded, width: usize) -> LaneShape {
    let dims = loaded.model.dims();
    LaneShape {
        groups: 3,
        width,
        positions: dims.max_target_positions,
        layers: dims.decoder_layers,
        d_model: dims.d_model,
        capture_heads: loaded.weights.manifest().alignment_heads.len(),
        frames: dims.max_source_positions,
        decode_capture: true,
        patience: 1.0,
    }
}

type Outcome = (WindowResult, Option<HeadAttention>);

fn run(
    model: &DeviceModel<'_>,
    loaded: &Loaded,
    inputs: &[Input],
    (capture, width): (bool, usize),
) -> TestResult<Vec<Outcome>> {
    let search = search(loaded)?;
    let rules = LaneRules::of(&search.rules);
    let heads = loaded.weights.manifest().alignment_heads.clone();
    let device = CudaLane::new(model, shape(loaded, width), &rules, StepLaunch::Graphs)?
        .with_alignment(&heads, loaded.weights.manifest().word_timing.post())?;
    let config = LaneConfig {
        steps_per_check: 8,
        rules,
    };
    let mut lane = WhisperLane::new(device, config)?;
    let mut out: Vec<Option<Outcome>> = vec![None; inputs.len()];
    let mut queue = (0..inputs.len()).peekable();
    while queue.peek().is_some() || !lane.is_idle() {
        while lane.free_groups() > 0 {
            let Some(i) = queue.next() else { break };
            let window = LaneWindow {
                input: Arc::clone(&inputs[i].0).into(),
                prompt: inputs[i].1.clone(),
                search: search.clone(),
                align: None,
                capture,
                tag: i,
            };
            lane.admit(window).map_err(|r| r.error)?;
        }
        for done in lane.advance(&mut OpenGate)?.finished {
            out[done.tag] = Some((done.result?, done.capture));
        }
    }
    out.into_iter()
        .map(|o| o.ok_or_else(|| "a window never finished".into()))
        .collect()
}

/// The FP32 host reference's most attended frame of every line of `sequence` on input `i`.
fn reference_argmax(loaded: &Loaded, input: &Input, sequence: &[u32]) -> TestResult<Vec<usize>> {
    let model = &loaded.model;
    let enc = model.encode(&input.0, None)?;
    let stages = model.teacher_forced(&model.cross_kv(&enc), sequence)?;
    let (n, frames) = (sequence.len(), model.dims().max_source_positions);
    let heads = &loaded.weights.manifest().alignment_heads;
    let mut out = Vec::with_capacity(n * heads.len());
    for p in 0..n {
        for [layer, head] in heads {
            let attn = &stages[&format!("dec_cross_attn{layer}")];
            let at = (head * n + p) * frames;
            out.push(argmax(&attn[at..at + frames]));
        }
    }
    Ok(out)
}

fn argmax(v: &[f32]) -> usize {
    v.iter()
        .enumerate()
        .fold((0, f32::NEG_INFINITY), |best, (i, x)| {
            if *x > best.1 { (i, *x) } else { best }
        })
        .0
}

#[test]
fn a_captured_decode_on_the_device_matches_the_reference_attention() -> TestResult {
    let Some(runtime) = gpu::runtime() else {
        return Ok(());
    };
    let loaded = loaded()?;
    let oracle = greedy_oracle()?;
    let inputs: Vec<Input> = oracle
        .sequences
        .iter()
        .map(|s| Ok((Arc::from(features(s.input)?), s.prompt.clone())))
        .collect::<TestResult<_>>()?;
    let model = DeviceModel::new(&runtime, &loaded.weights)?;
    let captured = run(&model, loaded, &inputs, (true, 1))?;
    let plain = run(&model, loaded, &inputs, (false, 1))?;
    let wide = run(&model, loaded, &inputs, (true, 5))?;
    for (i, ((result, capture), (want, want_capture))) in wide.iter().zip(&captured).enumerate() {
        assert_eq!(
            result, want,
            "input {i}: the width-5 lane changed the decode"
        );
        let (got, want) = (capture.as_ref(), want_capture.as_ref());
        assert_eq!(
            got.map(|c| (c.positions, c.heads, c.frames)),
            want.map(|c| (c.positions, c.heads, c.frames)),
            "input {i}"
        );
        let bits = |c: Option<&HeadAttention>| {
            c.map(|c| c.values.iter().map(|v| v.to_bits()).collect::<Vec<_>>())
        };
        assert!(
            bits(got) == bits(want),
            "input {i}: the width-5 lane captured other values"
        );
    }
    let search = search(loaded)?;
    let (mut lines, mut differing) = (0usize, 0usize);
    for (i, ((result, capture), (want, _))) in captured.iter().zip(&plain).enumerate() {
        assert_eq!(result, want, "input {i}: the capture changed the decode");
        let capture = capture
            .as_ref()
            .ok_or("a capturing window came back without it")?;
        let tokens = &result.hypotheses[0].tokens;
        let mut sequence = inputs[i].1.clone();
        sequence.extend(tokens);
        let limit = step_limit(inputs[i].1.len(), search.max_new_tokens)?;
        let fed = if tokens.len() < limit {
            sequence.len()
        } else {
            sequence.len() - 1
        };
        assert_eq!(capture.positions, fed, "input {i}");
        for line in capture.values.chunks_exact(capture.frames) {
            let sum: f32 = line.iter().sum();
            assert!(
                (sum - 1.0).abs() <= SUM_SLACK,
                "input {i}: a line sums to {sum}"
            );
        }
        let want = reference_argmax(loaded, &inputs[i], &sequence[..fed])?;
        for (k, line) in capture.values.chunks_exact(capture.frames).enumerate() {
            lines += 1;
            if argmax(line) != want[k] {
                differing += 1;
            }
        }
    }
    let eot = search.rules.special.eot;
    let same = oracle
        .sequences
        .iter()
        .zip(&captured)
        .filter(|(o, (r, _))| {
            let want = o.tokens.strip_suffix(&[eot]).unwrap_or(&o.tokens);
            r.hypotheses[0].tokens.starts_with(want)
        })
        .count();
    let share = differing as f64 / lines.max(1) as f64;
    eprintln!(
        "{differing} of {lines} captured lines attend another frame than the reference; {same} \
         of {} windows decode transformers' tokens",
        captured.len()
    );
    assert!(
        share <= ARGMAX_DIFFERING,
        "{differing} of {lines} lines differ"
    );
    Ok(())
}
