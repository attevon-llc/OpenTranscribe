//! The CPU backend's decoder (`ot_whisper::cpu::CpuStepper`) on the host decode lane, on the
//! synthetic Whisper (O-synth-T): the parity rule of `docs/design/v080_cpu_whisper_plan.md`
//! section 5.
//!
//! - Every teacher-forced step's logits agree with the FP32 host reference.
//! - Greedy tokens of all eight inputs equal `transformers`' (the oracle) and the host lane's.
//! - Beam 5 gives the host lane's tokens, and the same bits at any group count, arrival order and
//!   thread count: a window decodes the same solo and among others (the engine's rule).

mod common;

use std::sync::{Arc, OnceLock};

use common::{Loaded, TestResult, features, greedy_oracle, loaded, logit_rules};
use ot_whisper::cpu::{Compute, CpuModel, CpuStepper};
use ot_whisper::lane::host::{HostLane, ModelStepper, RowStep, RowStepper};
use ot_whisper::lane::{
    LaneConfig, LaneDevice, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane,
};
use ot_whisper::parity::compare_f32;
use ot_whisper::reference::search::{Strategy, WindowResult, WindowSearch};

/// Logits of the CPU step against the reference step, the encoder's difference included: the
/// plan's cap (section 5). The run prints the largest measured value; the first run on
/// 2026-12-06 measured 1.48e-5 at position 1.
const STEP_REL_L2: f64 = 1e-4;

/// One oracle input: its features and prompt.
type Input = (Arc<[f32]>, Vec<u32>);

fn inputs() -> TestResult<Vec<Input>> {
    greedy_oracle()?
        .sequences
        .into_iter()
        .map(|s| Ok((Arc::from(features(s.input)?), s.prompt)))
        .collect()
}

/// The CPU model at `threads` threads, built once per count.
fn cpu(threads: usize) -> TestResult<&'static CpuModel> {
    static MODELS: OnceLock<Vec<CpuModel>> = OnceLock::new();
    let model = &loaded()?.model;
    let models = MODELS.get_or_init(|| {
        [1, 2, 4]
            .into_iter()
            .filter_map(|n| {
                Some(CpuModel::new(
                    model.clone(),
                    Arc::new(Compute::new(n).ok()?),
                ))
            })
            .collect()
    });
    models
        .iter()
        .find(|m| m.threads() == threads)
        .ok_or_else(|| format!("no CPU model at {threads} threads").into())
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

fn shape(loaded: &Loaded, (groups, width): (usize, usize)) -> LaneShape {
    let dims = loaded.model.dims();
    LaneShape {
        groups,
        width,
        positions: dims.max_target_positions,
        layers: dims.decoder_layers,
        d_model: dims.d_model,
        capture_heads: 0,
        frames: dims.max_source_positions,
        replay_rows: 0,
        patience: 1.0,
    }
}

/// Decodes `order` of `inputs` on `device`, admitting as groups free up; results by input.
fn run<D: LaneDevice>(
    device: D,
    rules: LaneRules,
    inputs: &[Input],
    search: &WindowSearch,
    order: &[usize],
) -> TestResult<Vec<WindowResult>> {
    let config = LaneConfig {
        steps_per_check: 8,
        rules,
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

/// `inputs` in `order` on the CPU lane of `geometry` at `threads` threads.
fn cpu_lane(
    inputs: &[Input],
    search: &WindowSearch,
    order: &[usize],
    geometry: (usize, usize),
    threads: usize,
) -> TestResult<Vec<WindowResult>> {
    let loaded = loaded()?;
    let shape = shape(loaded, geometry);
    let rules = LaneRules::of(&search.rules);
    let stepper = CpuStepper::new(cpu(threads)?, shape.rows(), shape.positions);
    let device = HostLane::new(stepper, shape, rules.clone());
    run(device, rules, inputs, search, order)
}

#[test]
fn every_teacher_forced_step_matches_the_reference() -> TestResult {
    let loaded = loaded()?;
    let model = &loaded.model;
    let sequence = greedy_oracle()?.sequences.remove(0);
    let feats = features(sequence.input)?;
    let mut stepper = CpuStepper::new(cpu(2)?, 1, model.dims().max_target_positions);
    let window = stepper.encode(&feats)?;
    let xkv = model.cross_kv(&model.encode(&feats, None)?);
    let mut cache = model.new_cache();
    let tokens: Vec<u32> = sequence
        .prompt
        .iter()
        .chain(&sequence.tokens)
        .copied()
        .collect();
    let mut worst = (0.0f64, 0usize);
    for (pos, token) in tokens.iter().enumerate() {
        let hist = vec![0i32; pos + 1];
        let ours = stepper.step(&window, 0, *token, &hist)?;
        let want = model.step(&mut cache, &xkv, *token)?.logits;
        let rel_l2 = compare_f32(&ours, &want)?.rel_l2;
        if rel_l2 > worst.0 {
            worst = (rel_l2, pos);
        }
    }
    eprintln!(
        "step logits vs host: largest rel_l2 {:.3e} at position {} of {}",
        worst.0,
        worst.1,
        tokens.len()
    );
    assert!(
        worst.0 <= STEP_REL_L2,
        "position {}: relative L2 {:.3e}",
        worst.1,
        worst.0
    );
    Ok(())
}

#[test]
fn a_batched_step_gives_every_row_the_bits_it_gets_alone() -> TestResult {
    // Rows of two windows in one step (as a lane of two groups steps them) against each row
    // stepped alone on a fresh stepper: the stepper-level form of the engine's rule.
    let loaded = loaded()?;
    let positions = loaded.model.dims().max_target_positions;
    let oracle = greedy_oracle()?;
    let mut stepper = CpuStepper::new(cpu(2)?, 6, positions);
    let windows = oracle.sequences[..2]
        .iter()
        .map(|s| -> TestResult<_> { Ok(stepper.encode(&features(s.input)?)?) })
        .collect::<TestResult<Vec<_>>>()?;
    let rows: Vec<(usize, u32)> = vec![(0, 50), (0, 7), (0, 300), (1, 1999), (1, 9), (0, 64)];
    let hists: Vec<Vec<i32>> = (0..rows.len()).map(|r| vec![r as i32]).collect();
    let steps: Vec<RowStep<'_, _>> = rows
        .iter()
        .zip(&hists)
        .enumerate()
        .map(|(r, ((w, token), hist))| RowStep {
            window: &windows[*w],
            row: r,
            token: *token,
            hist,
            capture: r == 2,
        })
        .collect();
    let batch = stepper.step_rows(&steps)?;
    for (r, (step, out)) in steps.iter().zip(&batch).enumerate() {
        let mut alone = CpuStepper::new(cpu(1)?, 6, positions);
        let solo = alone.step_rows(std::slice::from_ref(step))?.remove(0);
        let bits = |v: &[f32]| v.iter().map(|x| x.to_bits()).collect::<Vec<_>>();
        assert_eq!(bits(&out.logits), bits(&solo.logits), "row {r}: logits");
        assert_eq!(out.cross, solo.cross, "row {r}: captured cross-attention");
    }
    Ok(())
}

#[test]
fn greedy_tokens_equal_transformers_and_the_host_lane() -> TestResult {
    let loaded = loaded()?;
    let inputs = inputs()?;
    let search = search(loaded, 1, 80)?;
    let order: Vec<usize> = (0..inputs.len()).rev().collect();
    let ours = cpu_lane(&inputs, &search, &order, (3, 1), 2)?;
    let shape = shape(loaded, (3, 1));
    let rules = LaneRules::of(&search.rules);
    let host = HostLane::new(
        ModelStepper::new(&loaded.model, shape.rows(), shape.positions),
        shape,
        rules.clone(),
    );
    let want = run(host, rules, &inputs, &search, &order)?;
    let eot = loaded.weights.manifest().tokens.eot;
    for ((sequence, ours), host) in greedy_oracle()?.sequences.iter().zip(&ours).zip(&want) {
        let ours = &ours.hypotheses[0].tokens;
        assert_eq!(ours, &host.hypotheses[0].tokens, "input {}", sequence.input);
        let oracle = match sequence.tokens.split_last() {
            Some((last, rest)) if *last == eot => rest,
            _ => sequence.tokens.as_slice(),
        };
        assert_eq!(
            &ours[..oracle.len().min(ours.len())],
            oracle,
            "input {}",
            sequence.input
        );
    }
    Ok(())
}

#[test]
fn beam_5_is_the_same_bits_solo_and_among_others_at_any_thread_count() -> TestResult {
    let loaded = loaded()?;
    let inputs = inputs()?;
    let search = search(loaded, 5, 24)?;
    let forward: Vec<usize> = (0..inputs.len()).collect();
    let solo = cpu_lane(&inputs, &search, &forward, (1, 5), 1)?;
    let shuffled = [5, 2, 7, 0, 3, 6, 1, 4];
    for (groups, order, threads) in [(8, &forward[..], 2), (3, &shuffled[..], 4)] {
        let got = cpu_lane(&inputs, &search, order, (groups, 5), threads)?;
        assert_eq!(
            got, solo,
            "G = {groups}, order {order:?}, {threads} threads"
        );
    }
    let shape = shape(loaded, (8, 5));
    let rules = LaneRules::of(&search.rules);
    let host = HostLane::new(
        ModelStepper::new(&loaded.model, shape.rows(), shape.positions),
        shape,
        rules.clone(),
    );
    let want = run(host, rules, &inputs, &search, &forward)?;
    for (i, (ours, host)) in solo.iter().zip(&want).enumerate() {
        assert_eq!(
            ours.hypotheses[0].tokens, host.hypotheses[0].tokens,
            "input {i}: beam 5 tokens differ from the host reference"
        );
    }
    Ok(())
}
