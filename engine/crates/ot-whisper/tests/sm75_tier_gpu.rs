//! Native Whisper on the sm_75 tier (Turing, the T4 of `engine/config/profiles/t4-16g.toml`):
//! the fused encoder attention needs `mma.sync` and `cp.async`, which the sm_75 tier lacks, so
//! there the encoder runs the unfused attention (scores and values as cuBLASLt products, a row
//! softmax between them). The runtime is opened with its tier limited to sm_75, so an sm_80 card
//! loads every area's sm_75 variant and takes the path a T4 takes.
//!
//! - The model loads and its encoder runs: each window's cross K/V against the FP32 host
//!   encoder's within the FP16 noise the fused path is held to (`cuda_lane_gpu`).
//! - A decode lane over that encoder decodes every window to the end.
//!
//! Batch invariance of the unfused pass is probed in `batch_invariance_gpu`
//! (`the_unfused_sm75_encoder_pass_is_batch_invariant`).
//!
//! GPU only, under the guard of `tests/gpu` (`OT_WHISPER_REQUIRE_GPU=1`, never GPU 0):
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_WHISPER_REQUIRE_GPU=1 \
//!     cargo test -p ot-whisper --features kernels --test sm75_tier_gpu -- --nocapture

#[expect(
    dead_code,
    reason = "the shared synthetic-model helpers of every test binary; this one needs the \
              loader, the inputs, the prompts and the rules"
)]
mod common;
#[expect(
    dead_code,
    reason = "the card guard of every GPU test binary; this one opens only tier-limited runtimes"
)]
mod gpu;

use std::sync::Arc;

use common::{TestResult, features, greedy_oracle, loaded, logit_rules};
use cudakit::{Options, PtxTier};
use ot_whisper::cuda::encoder::{CrossSlots, DeviceEncoder};
use ot_whisper::cuda::{CudaLane, DeviceModel, StepLaunch};
use ot_whisper::input::WindowSource;
use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::lane::{LaneConfig, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane};
use ot_whisper::parity::compare_f32;
use ot_whisper::reference::dec::Rounding;
use ot_whisper::reference::dec_step::LaneState;
use ot_whisper::reference::search::{Strategy, WindowSearch};
use ot_whisper::xkv::XkvLayout;

/// The largest relative L2 of the device's cross K/V against the FP32 host encoder's: the fused
/// path's bound in `cuda_lane_gpu` (measured 6.2e-3 there).
const ENCODER_REL_L2: f64 = 1e-2;

fn turing() -> Option<WhisperRuntime> {
    gpu::runtime_with(Options {
        tier: Some(PtxTier::Sm75),
        ..Options::default()
    })
}

/// One oracle input: its features and prompt.
type Input = (Arc<[f32]>, Vec<u32>);

fn inputs() -> TestResult<Vec<Input>> {
    greedy_oracle()?
        .sequences
        .into_iter()
        .map(|s| Ok((Arc::from(features(s.input)?), s.prompt)))
        .collect()
}

#[test]
fn the_model_loads_and_encodes_on_the_sm75_tier_within_fp16_noise() -> TestResult {
    let Some(runtime) = turing() else {
        return Ok(());
    };
    assert_eq!(runtime.ptx_tier(), PtxTier::Sm75);
    let loaded = loaded()?;
    let model = DeviceModel::new(&runtime, &loaded.weights)?;
    let dims = model.dims();
    let mut encoder = DeviceEncoder::new(&model, 1)?;
    let mut slots = CrossSlots::new(&runtime, XkvLayout::new(&dims, 1))?;
    let host = &loaded.model;
    for (i, input) in inputs()?.iter().enumerate() {
        let source: WindowSource = Arc::clone(&input.0).into();
        encoder.encode(&model, &[&source], &[0], &mut slots)?;
        let kv: Vec<f32> = runtime
            .stream()
            .clone_dtoh(&slots.kv)?
            .iter()
            .map(|b| half::f16::from_bits(*b).to_f32())
            .collect();
        let mut state = LaneState::new(host, 1, 1, 1);
        state.load_window(host, &host.encode(&input.0, None)?, 0, Rounding::Fp32);
        let agreement = compare_f32(&kv, &state.xkv)?;
        eprintln!(
            "sm_75 input {i}: cross K/V rel_l2 {:.3e}, max_abs {:.3e}",
            agreement.rel_l2, agreement.max_abs
        );
        assert!(
            agreement.rel_l2 <= ENCODER_REL_L2,
            "input {i}: rel_l2 {} over {ENCODER_REL_L2}",
            agreement.rel_l2
        );
    }
    Ok(())
}

#[test]
fn a_lane_decodes_every_window_on_the_sm75_tier() -> TestResult {
    let Some(runtime) = turing() else {
        return Ok(());
    };
    let loaded = loaded()?;
    let inputs = inputs()?;
    let model = DeviceModel::new(&runtime, &loaded.weights)?;
    let dims = model.dims();
    let search = WindowSearch {
        rules: logit_rules(&loaded.weights)?,
        strategy: Strategy::Beam {
            width: 5,
            patience: 1.0,
        },
        length_penalty: 1.0,
        max_new_tokens: Some(24),
        max_initial_timestamp_index: 50,
        num_hypotheses: 1,
        detect_language: false,
    };
    let shape = LaneShape::of_model(&dims, 3, 5);
    let rules = LaneRules::of(&search.rules);
    let device = CudaLane::new(&model, shape, &rules, StepLaunch::Graphs)?;
    let config = LaneConfig {
        steps_per_check: 8,
        rules,
    };
    let mut lane = WhisperLane::new(device, config)?;
    let mut finished = vec![false; inputs.len()];
    let mut queue = (0..inputs.len()).peekable();
    while queue.peek().is_some() || !lane.is_idle() {
        while lane.free_groups() > 0 {
            let Some(i) = queue.next() else { break };
            let window = LaneWindow {
                input: Arc::clone(&inputs[i].0).into(),
                prompt: inputs[i].1.clone(),
                search: search.clone(),
                align: None,
                capture: false,
                tag: i,
            };
            lane.admit(window).map_err(|r| r.error)?;
        }
        for done in lane.advance(&mut OpenGate)?.finished {
            let result = done.result?;
            assert!(
                !result.hypotheses.is_empty(),
                "window {} has no hypothesis",
                done.tag
            );
            finished[done.tag] = true;
        }
    }
    assert!(finished.iter().all(|f| *f), "{finished:?}");
    Ok(())
}
