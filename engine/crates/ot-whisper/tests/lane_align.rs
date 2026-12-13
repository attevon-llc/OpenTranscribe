//! The alignment through the decode lane on the synthetic Whisper, on the FP32 host reference
//! device and the CPU backend.
//!
//! A window that asks for alignment is aligned on its best hypothesis, teacher-forced with
//! capture on, after its search. The matrix and the token probabilities the lane returns
//! must be what the host reference computes from the model's teacher-forced pass over the same
//! sequence (`reference::align::post` and `token_prob`, which `tests/walign_logic.rs` checks
//! against CTranslate2 4.8.4's own `align`), the DTW path through them the same, and the decode
//! itself unchanged by the alignments beside it.
//!
//! The lane aligns a window in one pass of rows, one per position of the sequence, never one
//! decode step per position: its matrix and token probabilities must be the stepwise replay's
//! (`reference::replay::stepwise`) bit for bit, so the word times are too, and the lane must
//! spend no group-step on a replay.

mod common;

use std::sync::{Arc, Mutex, OnceLock, PoisonError};

use common::{Loaded, TestResult, features, greedy_oracle, loaded, logit_rules};
use ot_whisper::align::AlignMatrix;
use ot_whisper::cpu::{Compute, CpuModel, CpuStepper};
use ot_whisper::lane::host::{EncodeMemo, HostLane, ModelStepper, RowStepper};
use ot_whisper::lane::{
    AlignRequest, LaneConfig, LaneError, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane,
};
use ot_whisper::observe::{Direction, Memory, ModelObserver, StepKind, TransferKind};
use ot_whisper::reference::align::{AlignItem, AlignPost, post, token_prob};
use ot_whisper::reference::replay::{AlignHeads, stepwise};
use ot_whisper::reference::search::{Arithmetic, Strategy, WindowResult, WindowSearch};

/// Inputs decoded: enough windows to refill a lane of three groups.
const INPUTS: usize = 5;

/// Mel frames per input: one full window, shorter ones, and one below the encoder stride.
const NUM_FRAMES: [usize; INPUTS] = [3000, 2000, 1, 2900, 700];

fn memo() -> Arc<EncodeMemo> {
    static MEMO: OnceLock<Arc<EncodeMemo>> = OnceLock::new();
    Arc::clone(MEMO.get_or_init(Arc::default))
}

fn search(loaded: &Loaded, width: usize) -> TestResult<WindowSearch> {
    Ok(WindowSearch {
        rules: logit_rules(&loaded.weights)?,
        strategy: Strategy::Beam {
            width,
            patience: 1.0,
        },
        length_penalty: 1.0,
        // As tests/lane_synth.rs: CTranslate2's limit of 42 steps, past the greedy oracle's 40.
        max_new_tokens: Some(80),
        max_initial_timestamp_index: 50,
        num_hypotheses: 1,
        detect_language: false,
    })
}

fn shape(loaded: &Loaded, (groups, width): (usize, usize), capture: bool) -> LaneShape {
    let dims = loaded.model.dims();
    let mut shape = LaneShape {
        groups,
        width,
        positions: dims.max_target_positions,
        layers: dims.decoder_layers,
        d_model: dims.d_model,
        capture_heads: 0,
        frames: dims.max_source_positions,
        replay_rows: 0,
        patience: 1.0,
    };
    if capture {
        shape.capture_heads = loaded.weights.manifest().alignment_heads.len();
        shape.replay_rows = shape.replay_rows_needed();
    }
    shape
}

type Outcome = (WindowResult, Option<AlignMatrix>);

/// Group-steps a lane reported, by kind: prompt, search, replay.
#[derive(Debug, Default)]
struct Steps(Mutex<[u64; 3]>);

impl Steps {
    fn of(&self, kind: StepKind) -> u64 {
        let at = match kind {
            StepKind::Prompt => 0,
            StepKind::Search => 1,
            StepKind::Replay => 2,
        };
        self.0.lock().unwrap_or_else(PoisonError::into_inner)[at]
    }
}

impl ModelObserver for Steps {
    fn transfer(&self, _: Direction, _: TransferKind, _: u64, _: Memory) {}

    fn group_steps(&self, kind: StepKind, steps: u64) {
        let at = match kind {
            StepKind::Prompt => 0,
            StepKind::Search => 1,
            StepKind::Replay => 2,
        };
        self.0.lock().unwrap_or_else(PoisonError::into_inner)[at] += steps;
    }
}

/// Decodes the inputs in a lane of `groups × width` rows, aligning each when `align`.
fn run(loaded: &Loaded, shape: (usize, usize), align: bool) -> TestResult<Vec<Outcome>> {
    Ok(run_counted(loaded, shape, align)?.0)
}

/// [`run`], with the group-steps the lane reported.
fn run_counted(
    loaded: &Loaded,
    shape: (usize, usize),
    align: bool,
) -> TestResult<(Vec<Outcome>, Arc<Steps>)> {
    run_on(loaded, shape, align, |s| {
        ModelStepper::new(&loaded.model, s.rows(), s.positions).with_memo(memo())
    })
}

/// [`run_counted`] on the stepper `stepper` makes for the lane's shape.
fn run_on<S: RowStepper>(
    loaded: &Loaded,
    (groups, width): (usize, usize),
    align: bool,
    stepper: impl FnOnce(&LaneShape) -> S,
) -> TestResult<(Vec<Outcome>, Arc<Steps>)> {
    let search = search(loaded, width)?;
    let shape = shape(loaded, (groups, width), align);
    let rules = LaneRules::of(&search.rules);
    let stepper = stepper(&shape);
    let heads = loaded.weights.manifest().alignment_heads.clone();
    let device = HostLane::new(stepper, shape, rules.clone())
        .with_alignment_heads(heads, loaded.weights.manifest().word_timing.post());
    let config = LaneConfig {
        steps_per_check: 4,
        rules,
    };
    let steps = Arc::new(Steps::default());
    let observer: Arc<dyn ModelObserver> = steps.clone();
    let mut lane = WhisperLane::new(device, config)?.with_observer(observer);
    let oracle = greedy_oracle()?;
    let mut out: Vec<Option<Outcome>> = vec![None; INPUTS];
    let mut queue = (0..INPUTS).peekable();
    while queue.peek().is_some() || !lane.is_idle() {
        while lane.free_groups() > 0 {
            let Some(i) = queue.next() else { break };
            let prompt = oracle.sequences[i].prompt.clone();
            let window = LaneWindow {
                input: Arc::<[f32]>::from(features(oracle.sequences[i].input)?).into(),
                align: align.then(|| AlignRequest {
                    start_sequence: prompt[..prompt.len() - 1].to_vec(),
                    num_frames: NUM_FRAMES[i],
                }),
                capture: false,
                prompt,
                search: search.clone(),
                tag: i,
            };
            lane.admit(window).map_err(|r| r.error)?;
        }
        for done in lane.advance(&mut OpenGate)?.finished {
            out[done.tag] = Some((done.result?, done.alignment));
        }
    }
    let out = out
        .into_iter()
        .map(|o| o.ok_or_else(|| "a window never finished".into()))
        .collect::<TestResult<Vec<_>>>()?;
    Ok((out, steps))
}

/// The teacher-forced sequence of `text` on input `i` and its item: the start sequence,
/// `<|notimestamps|>`, the text and `<|endoftext|>`.
fn sequence_of(loaded: &Loaded, i: usize, text: &[u32]) -> TestResult<(Vec<u32>, AlignItem)> {
    let t = loaded.weights.manifest().tokens;
    let oracle = greedy_oracle()?;
    let prompt = &oracle.sequences[i].prompt;
    let mut sequence = prompt[..prompt.len() - 1].to_vec();
    let first = sequence.len();
    sequence.push(t.no_timestamps);
    sequence.extend(text);
    sequence.push(t.eot);
    let item = AlignItem {
        tokens: sequence.len(),
        first,
        frames: NUM_FRAMES[i] / 2,
    };
    Ok((sequence, item))
}

/// The stepwise replay of `text` on input `i` on a one-row `stepper`: one decode step per
/// position.
fn stepwise_reference<S: RowStepper>(
    loaded: &Loaded,
    i: usize,
    text: &[u32],
    mut stepper: S,
) -> TestResult<AlignMatrix> {
    let manifest = loaded.weights.manifest();
    let (sequence, item) = sequence_of(loaded, i, text)?;
    let dims = loaded.model.dims();
    let window = stepper.encode(&features(greedy_oracle()?.sequences[i].input)?)?;
    let heads = AlignHeads {
        heads: &manifest.alignment_heads,
        frames: dims.max_source_positions,
        post: manifest.word_timing.post(),
        eot: manifest.tokens.eot,
        arithmetic: LaneRules::of(&search(loaded, 1)?.rules).arithmetic,
    };
    Ok(stepwise(
        &mut stepper,
        (&window, 0),
        &sequence,
        item,
        &heads,
    )?)
}

fn bits(values: &[f32]) -> Vec<u32> {
    values.iter().map(|v| v.to_bits()).collect()
}

/// The host reference's matrix and text-token probabilities of `text` on input `i`.
fn reference(loaded: &Loaded, i: usize, text: &[u32]) -> TestResult<AlignMatrix> {
    let manifest = loaded.weights.manifest();
    let t = manifest.tokens;
    let oracle = greedy_oracle()?;
    let (sequence, item) = sequence_of(loaded, i, text)?;
    let first = item.first;
    let model = &loaded.model;
    let enc = model.encode(&features(oracle.sequences[i].input)?, None)?;
    let stages = model.teacher_forced(&model.cross_kv(&enc), &sequence)?;
    let (n, frames) = (sequence.len(), model.dims().max_source_positions);
    let heads = &manifest.alignment_heads;
    let mut probs = vec![0.0f32; n * heads.len() * frames];
    for (a, [layer, head]) in heads.iter().enumerate() {
        let attn = &stages[&format!("dec_cross_attn{layer}")];
        for p in 0..n {
            let src = (head * n + p) * frames;
            let dst = (p * heads.len() + a) * frames;
            probs[dst..dst + frames].copy_from_slice(&attn[src..src + frames]);
        }
    }
    let logits = &stages["logits"];
    let vocab = logits.len() / n;
    Ok(AlignMatrix {
        rows: item.rows(),
        frames: item.frames,
        values: post(
            &probs,
            (heads.len(), frames),
            item,
            AlignPost::default(),
            Arithmetic::F32,
        )?,
        text_token_probs: (0..text.len())
            .map(|k| {
                let p = first + k;
                token_prob(
                    &logits[p * vocab..(p + 1) * vocab],
                    sequence[p + 1],
                    t.eot,
                    Arithmetic::F32,
                )
            })
            .collect(),
    })
}

fn close(a: &[f32], b: &[f32], tol: f32) -> bool {
    a.len() == b.len() && a.iter().zip(b).all(|(x, y)| (x - y).abs() <= tol)
}

/// The lane's aligned results equal its unaligned ones, and each matrix the reference's.
fn check_lane(loaded: &Loaded, width: usize) -> TestResult<Vec<WindowResult>> {
    let eot = loaded.weights.manifest().tokens.eot;
    let aligned = run(loaded, (3, width), true)?;
    let plain = run(loaded, (3, width), false)?;
    let mut checked = 0;
    for (i, ((result, matrix), (want, none))) in aligned.iter().zip(&plain).enumerate() {
        assert_eq!(result, want, "input {i}: alignments changed the decode");
        assert!(none.is_none());
        let matrix = matrix
            .as_ref()
            .ok_or("an aligned window without a matrix")?;
        let text: Vec<u32> = result.hypotheses[0]
            .tokens
            .iter()
            .copied()
            .filter(|t| *t < eot)
            .collect();
        assert_eq!(matrix.rows, text.len() + 1, "input {i}");
        if NUM_FRAMES[i] < 2 {
            assert_eq!(matrix.frames, 0);
            assert!(matrix.alignment()?.pairs.is_empty());
            continue;
        }
        let expected = reference(loaded, i, &text)?;
        assert_eq!(matrix.frames, NUM_FRAMES[i] / 2);
        assert!(
            close(&matrix.values, &expected.values, 2e-4),
            "input {i}: the matrix differs from the reference"
        );
        assert!(
            close(&matrix.text_token_probs, &expected.text_token_probs, 1e-5),
            "input {i}: {:?} vs {:?}",
            matrix.text_token_probs,
            expected.text_token_probs
        );
        assert_eq!(
            matrix.alignment()?.pairs,
            expected.alignment()?.pairs,
            "input {i}"
        );
        assert_eq!(
            matrix.d2h_bytes(),
            (text.len() + 1) * (NUM_FRAMES[i] / 2) * 2 + text.len() * 4
        );
        checked += 1;
    }
    assert!(checked >= 3, "only {checked} windows aligned");
    Ok(aligned.into_iter().map(|(r, _)| r).collect())
}

/// The CPU backend at two threads, built once.
fn cpu() -> TestResult<&'static CpuModel> {
    static MODEL: OnceLock<Option<CpuModel>> = OnceLock::new();
    let model = &loaded()?.model;
    MODEL
        .get_or_init(|| CpuModel::new(model.clone(), Arc::new(Compute::new(2).ok()?)).ok())
        .as_ref()
        .ok_or_else(|| "no CPU model".into())
}

/// The lane's alignments on `stepper` equal the stepwise replay's on `alone`'s one-row
/// steppers bit for bit, and it spent no group-step replaying.
fn check_one_pass<S: RowStepper, A: RowStepper>(
    loaded: &Loaded,
    stepper: impl Fn(&LaneShape) -> S,
    alone: impl Fn() -> A,
) -> TestResult {
    let eot = loaded.weights.manifest().tokens.eot;
    for width in [1, 2] {
        let (aligned, steps) = run_on(loaded, (3, width), true, &stepper)?;
        assert_eq!(
            steps.of(StepKind::Replay),
            0,
            "width {width}: the lane spent group-steps replaying"
        );
        assert!(steps.of(StepKind::Search) > 0, "width {width}: no search");
        let mut checked = 0;
        for (i, (result, matrix)) in aligned.iter().enumerate() {
            let matrix = matrix
                .as_ref()
                .ok_or("an aligned window without a matrix")?;
            if NUM_FRAMES[i] < 2 {
                continue;
            }
            let text: Vec<u32> = result.hypotheses[0]
                .tokens
                .iter()
                .copied()
                .filter(|t| *t < eot)
                .collect();
            let want = stepwise_reference(loaded, i, &text, alone())?;
            assert_eq!((matrix.rows, matrix.frames), (want.rows, want.frames));
            assert_eq!(
                bits(&matrix.values),
                bits(&want.values),
                "input {i}: matrix"
            );
            assert_eq!(
                bits(&matrix.text_token_probs),
                bits(&want.text_token_probs),
                "input {i}: token probabilities"
            );
            assert_eq!(
                matrix.alignment()?,
                want.alignment()?,
                "input {i}: word times"
            );
            checked += 1;
        }
        assert!(
            checked >= 3,
            "width {width}: only {checked} windows aligned"
        );
    }
    Ok(())
}

#[test]
fn the_one_pass_alignment_is_the_stepwise_replay_bit_for_bit() -> TestResult {
    let loaded = loaded()?;
    let positions = loaded.model.dims().max_target_positions;
    check_one_pass(
        loaded,
        |s| ModelStepper::new(&loaded.model, s.rows(), s.positions).with_memo(memo()),
        || ModelStepper::new(&loaded.model, 1, positions).with_memo(memo()),
    )
}

#[test]
fn the_cpu_backends_one_pass_alignment_is_its_stepwise_replay_bit_for_bit() -> TestResult {
    // The CPU backend runs a pass's rows as one product per projection (`cpu::stepper`).
    let loaded = loaded()?;
    let (model, positions) = (cpu()?, loaded.model.dims().max_target_positions);
    check_one_pass(
        loaded,
        |s| CpuStepper::new(model, s.rows(), s.positions),
        || CpuStepper::new(model, 1, positions),
    )
}

#[test]
fn alignments_in_a_refilling_beam_lane_give_the_reference_alignment() -> TestResult {
    check_lane(loaded()?, 2)?;
    Ok(())
}

#[test]
fn alignments_in_a_greedy_lane_align_the_oracles_tokens() -> TestResult {
    let loaded = loaded()?;
    let eot = loaded.weights.manifest().tokens.eot;
    let results = check_lane(loaded, 1)?;
    for (sequence, result) in greedy_oracle()?.sequences.iter().zip(&results) {
        let want = match sequence.tokens.split_last() {
            Some((last, rest)) if *last == eot => rest,
            _ => sequence.tokens.as_slice(),
        };
        let ours = &result.hypotheses[0].tokens;
        assert_eq!(
            &ours[..want.len().min(ours.len())],
            want,
            "input {}",
            sequence.input
        );
    }
    Ok(())
}

#[test]
fn a_lane_without_capture_refuses_an_alignment_request() -> TestResult {
    let loaded = loaded()?;
    let search = search(loaded, 1)?;
    let shape = shape(loaded, (1, 1), false);
    let rules = LaneRules::of(&search.rules);
    let stepper = ModelStepper::new(&loaded.model, shape.rows(), shape.positions);
    let config = LaneConfig {
        steps_per_check: 4,
        rules: rules.clone(),
    };
    let mut lane = WhisperLane::new(HostLane::new(stepper, shape, rules), config)?;
    let window = LaneWindow {
        input: Arc::<[f32]>::from(Vec::new()).into(),
        prompt: vec![536, 537, 542, 546],
        search,
        align: Some(AlignRequest {
            start_sequence: vec![536, 537, 542],
            num_frames: 3000,
        }),
        capture: false,
        tag: 0,
    };
    let rejected = lane.admit(window).err().ok_or("admitted")?;
    assert!(matches!(rejected.error, LaneError::Fit(m) if m.contains("alignment")));
    Ok(())
}
