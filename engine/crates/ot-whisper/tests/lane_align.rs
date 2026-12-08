//! The alignment replay through the decode lane on the synthetic
//! Whisper, on the FP32 host reference device.
//!
//! A window that asks for alignment replays its best hypothesis in its own group, teacher-forced
//! with capture on, after its search. The matrix and the token probabilities the lane returns
//! must be what the host reference computes from the model's teacher-forced pass over the same
//! sequence (`reference::align::post` and `token_prob`, which `tests/walign_logic.rs` checks
//! against CTranslate2 4.8.4's own `align`), the DTW path through them the same, and the decode
//! itself unchanged by the replays riding beside it.

mod common;

use std::sync::{Arc, OnceLock};

use common::{Loaded, TestResult, features, greedy_oracle, loaded, logit_rules};
use ot_whisper::align::AlignMatrix;
use ot_whisper::lane::host::{EncodeMemo, HostLane, ModelStepper};
use ot_whisper::lane::{
    AlignRequest, LaneConfig, LaneError, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane,
};
use ot_whisper::reference::align::{AlignItem, AlignPost, post, token_prob};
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

/// Decodes the inputs in a lane of `groups × width` rows, aligning each when `align`.
fn run(loaded: &Loaded, (groups, width): (usize, usize), align: bool) -> TestResult<Vec<Outcome>> {
    let search = search(loaded, width)?;
    let shape = shape(loaded, (groups, width), align);
    let rules = LaneRules::of(&search.rules);
    let stepper = ModelStepper::new(&loaded.model, shape.rows(), shape.positions).with_memo(memo());
    let heads = loaded.weights.manifest().alignment_heads.clone();
    let device = HostLane::new(stepper, shape, rules.clone())
        .with_alignment_heads(heads, loaded.weights.manifest().word_timing.post());
    let config = LaneConfig {
        steps_per_check: 4,
        rules,
    };
    let mut lane = WhisperLane::new(device, config)?;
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
    out.into_iter()
        .map(|o| o.ok_or_else(|| "a window never finished".into()))
        .collect()
}

/// The host reference's matrix and text-token probabilities of `text` on input `i`.
fn reference(
    loaded: &Loaded,
    i: usize,
    text: &[u32],
    num_frames: usize,
) -> TestResult<AlignMatrix> {
    let manifest = loaded.weights.manifest();
    let t = manifest.tokens;
    let oracle = greedy_oracle()?;
    let prompt = &oracle.sequences[i].prompt;
    let mut sequence = prompt[..prompt.len() - 1].to_vec();
    let first = sequence.len();
    sequence.push(t.no_timestamps);
    sequence.extend(text);
    sequence.push(t.eot);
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
    let item = AlignItem {
        tokens: n,
        first,
        frames: num_frames / 2,
    };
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
        assert_eq!(result, want, "input {i}: replays changed the decode");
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
        let expected = reference(loaded, i, &text, NUM_FRAMES[i])?;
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

#[test]
fn replays_in_a_refilling_beam_lane_give_the_reference_alignment() -> TestResult {
    check_lane(loaded()?, 2)?;
    Ok(())
}

#[test]
fn replays_in_a_greedy_lane_align_the_oracles_tokens() -> TestResult {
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
