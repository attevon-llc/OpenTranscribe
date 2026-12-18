//! The CUDA lane device on the synthetic Whisper:
//! the device encoder, the decoder step and the search kernels driven by the same
//! [`WhisperLane`] as the host reference lane (`tests/lane_synth.rs`).
//!
//! - The encoder stage: every window's cross K/V on the device against the FP32 host encoder's
//!   (relative L2).
//! - The decode path: the host reference of the device step (`reference::dec_step` with FP16
//!   rounding where the kernels store) is run on the device's own cross K/V, so the
//!   encoder's FP16 noise is held equal. Greedy choices must be that reference's but for a few
//!   near-ties of accumulation order. A beam 5 result's reported score must be the reference's
//!   score of its tokens, which pins `wsearch_beam_apply`'s scores, lengths, finished store and
//!   the history walk together. Which hypotheses a beam finishes is path-dependent: one flipped
//!   near-tie early on sends it elsewhere, so its tokens are compared with the host lane's in the
//!   output, not asserted.
//! - Step graphs and eager steps give bit-identical results at the same group count and order,
//!   and run to run.
//! - Every copy of the lane goes through page-locked memory, one download per check and one per
//!   finished window, and the results are those of the default run.
//! - A lane that only aligns (`LaneShape::aligning`, no decode-capture rows) allocates no capture
//!   buffer and passes no capture to its steps: it decodes bit for bit as the plain lane, and
//!   the driver's memory it takes is what `LaneFootprint` leases for it.
//!
//! Why the decode path is not judged against `transformers`' tokens directly: the synthetic
//! model's weights are wide (`init_std` 0.4), its cross-attention nearly one-hot, and its K/V
//! values reach 20, so the encoder's FP16 rounding (relative L2 about 6e-3) moves a later choice
//! by more than a nat (measured: input 1, token 19, 0.52 nats one way on the FP32 encoder's K/V,
//! 0.54 the other way on the device's). The real-model checks (token identity
//! against faster-whisper, WER) are measured by `scripts/bench/wn_oracle/run-baseline3.sh`.
//!
//! GPU only, under the guard of `tests/gpu` (`OT_WHISPER_REQUIRE_GPU=1`, never GPU 0):
//!
//!   CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_WHISPER_REQUIRE_GPU=1 \
//!     cargo test -p ot-whisper --features kernels --test cuda_lane_gpu -- --nocapture

mod common;
mod gpu;

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use common::{Loaded, TestResult, features, greedy_oracle, loaded, logit_rules};
use ot_whisper::cuda::encoder::{CrossSlots, DeviceEncoder};
use ot_whisper::cuda::footprint::LaneFootprint;
use ot_whisper::cuda::model::ModelOptions;
use ot_whisper::cuda::{CudaLane, DeviceModel, StepLaunch};
use ot_whisper::input::WindowSource;
use ot_whisper::lane::host::{HostLane, ModelStepper};
use ot_whisper::lane::state::flag;
use ot_whisper::lane::{
    LaneConfig, LaneDevice, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane,
};
use ot_whisper::observe::{
    Direction, Memory, ModelObserver, ModelOp, TransferCounts, TransferKind,
};
use ot_whisper::parity::compare_f32;
use ot_whisper::reference::dec::Rounding;
use ot_whisper::reference::dec_step::LaneState;
use ot_whisper::reference::search::{Strategy, WindowResult, WindowSearch};
use ot_whisper::search::{final_score, step_limit};
use ot_whisper::xkv::XkvLayout;

/// The largest relative L2 of the device's cross K/V against the FP32 host encoder's. FP16
/// storage through two wide layers; measured 6.2e-3 on input 1.
const ENCODER_REL_L2: f64 = 1e-2;

/// The largest log-probability a device greedy choice may lose to the FP16 host reference's own
/// on the same K/V, in nats. The reference rounds where the kernels round but does not sum in
/// their order, and on this model one FP16 step flips by up to 0.38 nats between the FP32 and
/// FP16 references on the same K/V; measured worst against the FP16 reference: 0.22.
const GREEDY_TIE: f32 = 0.35;

/// The largest share of greedy choices that may differ from the FP16 reference's. A structural
/// fault (a wrong history row, position or K/V slot) changes most choices; measured: 8 of 299.
const GREEDY_DIFFERING: f64 = 0.05;

/// The largest difference, in nats per token (length penalty 1), between the final score the
/// device's beam reports for its best hypothesis and the FP16 reference's score of the same tokens
/// on the same K/V: the accumulation order again, averaged over the hypothesis; measured worst
/// 0.0095.
const BEAM_SCORE: f32 = 0.02;

/// One oracle input: its features and prompt.
type Input = (Arc<[f32]>, Vec<u32>);

fn inputs() -> TestResult<Vec<Input>> {
    greedy_oracle()?
        .sequences
        .into_iter()
        .map(|s| Ok((Arc::from(features(s.input)?), s.prompt)))
        .collect()
}

fn search(Loaded { weights, .. }: &Loaded, width: usize, max_new: u32) -> TestResult<WindowSearch> {
    Ok(WindowSearch {
        rules: logit_rules(weights)?,
        strategy: Strategy::Beam {
            width,
            patience: 1.0,
        },
        length_penalty: 1.0,
        max_new_tokens: Some(max_new),
        max_initial_timestamp_index: 50,
        num_hypotheses: 1,
        detect_language: false,
    })
}

fn shape(loaded: &Loaded, groups: usize, width: usize) -> LaneShape {
    let dims = loaded.model.dims();
    LaneShape {
        groups,
        width,
        positions: dims.max_target_positions,
        layers: dims.decoder_layers,
        d_model: dims.d_model,
        capture_heads: 0,
        frames: dims.max_source_positions,
        decode_capture: false,
        patience: 1.0,
    }
}

/// Decodes `order` of `inputs` through `device`, admitting as groups free up; results by input.
fn run<D: LaneDevice>(
    device: D,
    inputs: &[Input],
    search: &WindowSearch,
    order: &[usize],
) -> TestResult<Vec<WindowResult>> {
    let config = LaneConfig {
        steps_per_check: 8,
        rules: LaneRules::of(&search.rules),
    };
    let mut lane = WhisperLane::new(device, config)?;
    let mut results: Vec<Option<WindowResult>> = vec![None; inputs.len()];
    let mut queue = order.iter().copied().peekable();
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
            results[done.tag] = Some(done.result?);
        }
    }
    results
        .into_iter()
        .map(|r| r.ok_or_else(|| "a window never finished".into()))
        .collect()
}

/// The CUDA lane's results for `order` in a lane of `groups × width`.
fn device(
    model: &DeviceModel<'_>,
    (loaded, inputs, search): (&Loaded, &[Input], &WindowSearch),
    order: &[usize],
    (groups, width): (usize, usize),
    launch: StepLaunch,
) -> TestResult<Vec<WindowResult>> {
    let rules = LaneRules::of(&search.rules);
    let lane = CudaLane::new(model, shape(loaded, groups, width), &rules, launch)?;
    run(lane, inputs, search, order)
}

/// Every window's cross K/V from the device encoder, `[slot][layer][k|v][head][frame][64]` as
/// FP32 values of the FP16 slots.
fn device_kv(model: &DeviceModel<'_>, inputs: &[Input]) -> TestResult<Vec<Vec<f32>>> {
    let dims = model.dims();
    let mut encoder = DeviceEncoder::new(model, 1)?;
    let mut slots = CrossSlots::new(model.runtime(), XkvLayout::new(&dims, 1))?;
    let mut out = Vec::new();
    for input in inputs {
        let source: WindowSource = Arc::clone(&input.0).into();
        encoder.encode(model, &[&source], &[0], &mut slots)?;
        let bits = model.runtime().stream().clone_dtoh(&slots.kv)?;
        out.push(
            bits.iter()
                .map(|b| half::f16::from_bits(*b).to_f32())
                .collect(),
        );
    }
    Ok(out)
}

/// The host reference of the device step (FP16 storage, `Rounding::Fp16`) on cross K/V `kv`:
/// CTranslate2's log-probabilities of the next token after the prompt and each prefix of
/// `tokens`, `tokens.len() + 1` rows.
fn host_log_probs(
    loaded: &Loaded,
    (kv, prompt, search): (&[f32], &[u32], &WindowSearch),
    tokens: &[u32],
) -> TestResult<Vec<Vec<f32>>> {
    let model = &loaded.model;
    let mut state = LaneState::new(model, 1, 1, 1);
    state.xkv.copy_from_slice(kv);
    (state.xslot[0], state.flags[0]) = (0, flag::ACTIVE);
    let fed: Vec<u32> = prompt.iter().chain(tokens).copied().collect();
    for (j, t) in fed.iter().enumerate() {
        state.tok[j] = i32::try_from(*t)?;
    }
    let mut rows = Vec::new();
    for j in 0..fed.len() {
        state.pos[0] = i32::try_from(j)?;
        let logits = state.step(model, Rounding::Fp16);
        if j + 1 >= prompt.len() {
            let generated = &tokens[..j + 1 - prompt.len()];
            rows.push(search.rules.log_probs(generated, logits));
        }
    }
    Ok(rows)
}

/// The host decoder's final score of `tokens` on cross K/V `kv` (the end token's
/// log-probability counted when the hypothesis ended before the step limit), length penalty 1.
fn host_score(
    loaded: &Loaded,
    ctx: (&[f32], &[u32], &WindowSearch),
    tokens: &[u32],
) -> TestResult<f32> {
    let (_, prompt, search) = ctx;
    let rows = host_log_probs(loaded, ctx, tokens)?;
    let mut sum: f32 = tokens
        .iter()
        .zip(&rows)
        .map(|(t, lp)| lp[*t as usize])
        .sum();
    if tokens.len() < step_limit(prompt.len(), search.max_new_tokens)? {
        sum += rows[tokens.len()][search.rules.special.eot as usize];
    }
    Ok(final_score(sum, tokens.len().max(1), 1.0))
}

#[test]
fn the_device_encoders_cross_kv_is_the_host_encoders_within_fp16_noise() -> TestResult {
    let Some(runtime) = gpu::runtime() else {
        return Ok(());
    };
    let loaded = loaded()?;
    let inputs = inputs()?;
    let model = DeviceModel::new(&runtime, &loaded.weights)?;
    let host = &loaded.model;
    for (i, (input, kv)) in inputs.iter().zip(device_kv(&model, &inputs)?).enumerate() {
        let mut state = LaneState::new(host, 1, 1, 1);
        state.load_window(host, &host.encode(&input.0, None)?, 0, Rounding::Fp32);
        let agreement = compare_f32(&kv, &state.xkv)?;
        eprintln!(
            "input {i}: cross K/V rel_l2 {:.3e}, max_abs {:.3e}",
            agreement.rel_l2, agreement.max_abs
        );
        assert!(
            agreement.rel_l2 <= ENCODER_REL_L2,
            "input {i}: {agreement:?}"
        );
    }
    Ok(())
}

#[test]
fn greedy_choices_on_the_device_are_the_fp16_references_up_to_rare_ties() -> TestResult {
    let Some(runtime) = gpu::runtime() else {
        return Ok(());
    };
    let loaded = loaded()?;
    let inputs = inputs()?;
    let model = DeviceModel::new(&runtime, &loaded.weights)?;
    let search = search(loaded, 1, 80)?;
    let order: Vec<usize> = (0..inputs.len()).rev().collect();
    let got = device(
        &model,
        (loaded, &inputs, &search),
        &order,
        (3, 1),
        StepLaunch::Graphs,
    )?;
    let kv = device_kv(&model, &inputs)?;
    let eot = search.rules.special.eot;
    let (mut worst, mut differing, mut choices_seen) = (0.0f32, 0, 0);
    for (i, result) in got.iter().enumerate() {
        let ours = &result.hypotheses[0].tokens;
        let rows = host_log_probs(loaded, (&kv[i], &inputs[i].1, &search), ours)?;
        let limit = step_limit(inputs[i].1.len(), search.max_new_tokens)?;
        // Each choice, and the end token when the window ended before its limit.
        let choices = ours
            .iter()
            .copied()
            .chain((ours.len() < limit).then_some(eot));
        for (k, (chosen, lp)) in choices.zip(&rows).enumerate() {
            choices_seen += 1;
            let best = lp.iter().copied().fold(f32::NEG_INFINITY, f32::max);
            let gap = best - lp[chosen as usize];
            if gap > 0.0 {
                differing += 1;
                eprintln!("input {i}, token {k}: the reference prefers another token by {gap:.4}");
            }
            worst = worst.max(gap);
        }
    }
    let oracle = greedy_oracle()?;
    let same = oracle
        .sequences
        .iter()
        .zip(&got)
        .filter(|(o, r)| {
            let want = o.tokens.strip_suffix(&[eot]).unwrap_or(&o.tokens);
            r.hypotheses[0].tokens.starts_with(want)
        })
        .count();
    eprintln!(
        "{differing} of {choices_seen} choices differ from the FP16 reference's, worst gap \
         {worst:.4}; {same} of {} windows equal transformers' tokens",
        got.len()
    );
    assert!(
        worst <= GREEDY_TIE,
        "a choice loses to the reference's by {worst}"
    );
    let share = f64::from(differing) / f64::from(choices_seen.max(1));
    assert!(
        share <= GREEDY_DIFFERING,
        "{differing} of {choices_seen} choices differ from the reference's"
    );
    Ok(())
}

#[test]
fn beam_5_scores_on_the_device_are_the_references_scores_of_its_tokens() -> TestResult {
    let Some(runtime) = gpu::runtime() else {
        return Ok(());
    };
    let loaded = loaded()?;
    let inputs = inputs()?;
    let model = DeviceModel::new(&runtime, &loaded.weights)?;
    let search = search(loaded, 5, 24)?;
    let forward: Vec<usize> = (0..inputs.len()).collect();
    let rules = LaneRules::of(&search.rules);
    let shape = shape(loaded, 8, 5);
    let stepper = ModelStepper::new(&loaded.model, shape.rows(), shape.positions);
    let host = run(
        HostLane::new(stepper, shape, rules),
        &inputs,
        &search,
        &forward,
    )?;
    let got = device(
        &model,
        (loaded, &inputs, &search),
        &forward,
        (8, 5),
        StepLaunch::Graphs,
    )?;
    let kv = device_kv(&model, &inputs)?;
    let mut worst = 0.0f32;
    for (i, result) in got.iter().enumerate() {
        let best = &result.hypotheses[0];
        let ctx = (&kv[i][..], &inputs[i].1[..], &search);
        let rescored = host_score(loaded, ctx, &best.tokens)?;
        let error = (best.score - rescored).abs();
        eprintln!(
            "window {i}: device score {:.4}, reference {rescored:.4}{}",
            best.score,
            if best.tokens == host[i].hypotheses[0].tokens {
                ""
            } else {
                " (the FP32 host lane chose other tokens)"
            }
        );
        worst = worst.max(error);
    }
    assert!(
        worst <= BEAM_SCORE,
        "a beam score is {worst} from the reference's score of the same tokens"
    );
    Ok(())
}

#[test]
fn graphs_equal_eager_steps_at_the_same_group_count_and_order() -> TestResult {
    let Some(runtime) = gpu::runtime() else {
        return Ok(());
    };
    let loaded = loaded()?;
    let inputs = inputs()?;
    let model = DeviceModel::new(&runtime, &loaded.weights)?;
    let search = search(loaded, 5, 24)?;
    let forward: Vec<usize> = (0..inputs.len()).collect();
    let shuffled = [5, 2, 7, 0, 3, 6, 1, 4];
    let ctx = (loaded, &inputs[..], &search);
    for (groups, order) in [(8, &forward[..]), (3, &shuffled[..])] {
        let eager = device(&model, ctx, order, (groups, 5), StepLaunch::Eager)?;
        let graphs = device(&model, ctx, order, (groups, 5), StepLaunch::Graphs)?;
        assert_eq!(graphs, eager, "G = {groups}, order {order:?}");
        let again = device(&model, ctx, order, (groups, 5), StepLaunch::Graphs)?;
        assert_eq!(again, graphs, "run to run, G = {groups}");
    }
    Ok(())
}

/// Checks and finished windows a lane reported.
#[derive(Debug, Default)]
struct Checks(AtomicUsize);

impl ModelObserver for Checks {
    fn transfer(&self, _: Direction, _: TransferKind, _: u64, _: Memory) {}

    fn exec(&self, op: ModelOp, _items: usize, _seconds: f64) {
        if op == ModelOp::Decode {
            self.0.fetch_add(1, Ordering::SeqCst);
        }
    }
}

#[test]
fn every_lane_copy_is_pinned_one_per_check_and_one_per_finished_window() -> TestResult {
    let Some(runtime) = gpu::runtime() else {
        return Ok(());
    };
    let loaded = loaded()?;
    let inputs = inputs()?;
    let search = search(loaded, 5, 24)?;
    let order: Vec<usize> = (0..inputs.len()).collect();
    let plain = DeviceModel::new(&runtime, &loaded.weights)?;
    let want = device(
        &plain,
        (loaded, &inputs, &search),
        &order,
        (3, 5),
        StepLaunch::Graphs,
    )?;
    drop(plain);
    let counts = Arc::new(TransferCounts::default());
    let options = ModelOptions {
        observer: Arc::clone(&counts) as Arc<dyn ModelObserver>,
        tune: None,
    };
    let model = DeviceModel::with_options(&runtime, &loaded.weights, options)?;
    let rules = LaneRules::of(&search.rules);
    let lane = CudaLane::new(&model, shape(loaded, 3, 5), &rules, StepLaunch::Graphs)?;
    let checks = Arc::new(Checks::default());
    let config = LaneConfig {
        steps_per_check: 8,
        rules,
    };
    let mut lane = WhisperLane::new(lane, config)?
        .with_observer(Arc::clone(&checks) as Arc<dyn ModelObserver>);
    let mut got: Vec<Option<WindowResult>> = vec![None; inputs.len()];
    let mut queue = order.iter().copied().peekable();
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
            got[done.tag] = Some(done.result?);
        }
    }
    let got: Vec<WindowResult> = got.into_iter().flatten().collect();
    assert_eq!(got, want, "staged copies changed a result");
    for kind in TransferKind::ALL {
        if kind == TransferKind::Weights {
            continue;
        }
        for direction in [Direction::H2d, Direction::D2h] {
            assert_eq!(
                counts.copies(direction, kind, Memory::Pageable),
                0,
                "pageable {direction:?} copies of {kind:?}"
            );
        }
    }
    let downloads = counts.copies(Direction::D2h, TransferKind::Tokens, Memory::Pinned);
    let checks = checks.0.load(Ordering::SeqCst) as u64;
    assert_eq!(
        downloads,
        checks + inputs.len() as u64,
        "one download per check ({checks}) and per finished window ({})",
        inputs.len()
    );
    Ok(())
}

#[test]
fn an_aligning_only_lane_decodes_as_the_plain_lane_inside_its_footprint() -> TestResult {
    let Some(runtime) = gpu::runtime() else {
        return Ok(());
    };
    let loaded = loaded()?;
    let inputs = inputs()?;
    let model = DeviceModel::new(&runtime, &loaded.weights)?;
    let search = search(loaded, 5, 24)?;
    let order: Vec<usize> = (0..inputs.len()).collect();
    let (groups, width) = (3, 5);
    let manifest = loaded.weights.manifest();
    let heads = manifest.alignment_heads.clone();
    let aligning = shape(loaded, groups, width).aligning(heads.len());
    assert_eq!(
        aligning.capture_rows(),
        0,
        "an aligning lane has no capture rows"
    );
    let rules = LaneRules::of(&search.rules);
    let before = pool_in_use(&runtime)?;
    let lane = CudaLane::new(&model, aligning, &rules, StepLaunch::Graphs)?
        .with_alignment(&heads, manifest.word_timing.post())?;
    let used = pool_in_use(&runtime)?.saturating_sub(before);
    let footprint = LaneFootprint::of(&model.dims(), &aligning, false)?;
    eprintln!(
        "aligning-only lane {groups} x {width}: driver pool in use {used} bytes, footprint {} \
         (lane {}, encoder {}, replay {})",
        footprint.total(),
        footprint.lane,
        footprint.encoder,
        footprint.replay
    );
    // The bounds of `device_input_gpu`'s load-evict test: the footprint covers what the lane
    // takes and does not overstate it wildly.
    assert!(
        used <= footprint.total() + (64 << 20),
        "{used} allocated, {} leased",
        footprint.total()
    );
    assert!(
        footprint.total() <= 2 * used,
        "{} leased for {used} allocated",
        footprint.total()
    );
    let got = run(lane, &inputs, &search, &order)?;
    let want = device(
        &model,
        (loaded, &inputs, &search),
        &order,
        (groups, width),
        StepLaunch::Graphs,
    )?;
    assert_eq!(
        got, want,
        "alignment heads without capture rows changed a result"
    );
    Ok(())
}

/// Bytes the device's default memory pool holds for live allocations, once the stream is idle:
/// the driver's own count of what the lane's stream-ordered allocations (`cuMemAllocAsync`, as
/// cudarc allocates) take. Free memory (`cuMemGetInfo`) does not see them when the pool already
/// reserved the room (measured: 0 bytes for a 43 MB lane), so it cannot judge a footprint.
#[expect(
    unsafe_code,
    reason = "two driver queries the safe cudarc API does not wrap; the SAFETY notes state their contract"
)]
fn pool_in_use(runtime: &ot_whisper::kernels::WhisperRuntime) -> TestResult<u64> {
    use cudakit::cudarc::driver::sys;
    runtime.stream().synchronize()?;
    let device = runtime.gpu().context().cu_device();
    let mut pool: sys::CUmemoryPool = std::ptr::null_mut();
    // SAFETY: `pool` is a valid out pointer and `device` the runtime's live device.
    unsafe { sys::cuDeviceGetDefaultMemPool(&raw mut pool, device) }.result()?;
    let mut used = 0u64;
    // SAFETY: `CU_MEMPOOL_ATTR_USED_MEM_CURRENT` writes one `cuuint64_t` through the pointer;
    // `pool` was just returned by the driver.
    unsafe {
        sys::cuMemPoolGetAttribute(
            pool,
            sys::CUmemPool_attribute::CU_MEMPOOL_ATTR_USED_MEM_CURRENT,
            (&raw mut used).cast(),
        )
    }
    .result()?;
    Ok(used)
}
