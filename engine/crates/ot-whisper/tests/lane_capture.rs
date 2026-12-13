//! A greedy window that captures its decode (the AlignAtt policy's input) through the decode
//! lane on the synthetic Whisper, on the FP32 host reference device.
//!
//! The capture must be the alignment heads' cross-attention of the model's teacher-forced pass
//! over the same tokens, at every position the row fed (the prompt, then each generated token
//! fed back), and the decode itself must not change because of it.

mod common;

use std::sync::{Arc, OnceLock};

use common::{Loaded, TestResult, features, greedy_oracle, loaded, logit_rules};
use ot_whisper::align::HeadAttention;
use ot_whisper::lane::host::{EncodeMemo, HostLane, ModelStepper};
use ot_whisper::lane::{
    AlignRequest, LaneConfig, LaneError, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane,
};
use ot_whisper::reference::search::{Strategy, WindowResult, WindowSearch};

/// Inputs decoded: enough windows to refill a lane of two groups.
const INPUTS: usize = 4;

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
        max_new_tokens: Some(80),
        max_initial_timestamp_index: 50,
        num_hypotheses: 1,
        detect_language: false,
    })
}

fn shape(loaded: &Loaded, groups: usize, capture: bool) -> LaneShape {
    let dims = loaded.model.dims();
    let mut shape = LaneShape {
        groups,
        width: 2,
        positions: dims.max_target_positions,
        layers: dims.decoder_layers,
        d_model: dims.d_model,
        capture_heads: 0,
        frames: dims.max_source_positions,
        decode_capture: false,
        patience: 1.0,
    };
    if capture {
        shape = shape
            .aligning(loaded.weights.manifest().alignment_heads.len())
            .capturing_decode();
    }
    shape
}

fn lane(
    loaded: &Loaded,
    capture: bool,
) -> TestResult<WhisperLane<HostLane<ModelStepper<'_>>, usize>> {
    lane_of(loaded, shape(loaded, 2, capture))
}

fn lane_of(
    loaded: &Loaded,
    shape: LaneShape,
) -> TestResult<WhisperLane<HostLane<ModelStepper<'_>>, usize>> {
    let search = search(loaded, 1)?;
    let rules = LaneRules::of(&search.rules);
    let stepper = ModelStepper::new(&loaded.model, shape.rows(), shape.positions).with_memo(memo());
    let heads = loaded.weights.manifest().alignment_heads.clone();
    let device = HostLane::new(stepper, shape, rules.clone())
        .with_alignment_heads(heads, loaded.weights.manifest().word_timing.post());
    let config = LaneConfig {
        steps_per_check: 4,
        rules,
    };
    Ok(WhisperLane::new(device, config)?)
}

type Outcome = (WindowResult, Option<HeadAttention>);

/// Decodes the inputs greedily, capturing each when `capture`.
fn run(loaded: &Loaded, capture: bool) -> TestResult<Vec<Outcome>> {
    let search = search(loaded, 1)?;
    let mut lane = lane(loaded, capture)?;
    let oracle = greedy_oracle()?;
    let mut out: Vec<Option<Outcome>> = vec![None; INPUTS];
    let mut queue = (0..INPUTS).peekable();
    while queue.peek().is_some() || !lane.is_idle() {
        while lane.free_groups() > 0 {
            let Some(i) = queue.next() else { break };
            let window = LaneWindow {
                input: Arc::<[f32]>::from(features(oracle.sequences[i].input)?).into(),
                prompt: oracle.sequences[i].prompt.clone(),
                search: search.clone(),
                align: None,
                capture,
                tag: i,
            };
            lane.admit(window).map_err(|r| r.error)?;
        }
        for done in lane.advance(&mut OpenGate)?.finished {
            assert!(done.alignment.is_none());
            out[done.tag] = Some((done.result?, done.capture));
        }
    }
    out.into_iter()
        .map(|o| o.ok_or_else(|| "a window never finished".into()))
        .collect()
}

/// The reference's alignment-head probabilities of `sequence` on input `i`,
/// `[positions][heads][frames]`.
fn reference(loaded: &Loaded, i: usize, sequence: &[u32]) -> TestResult<Vec<f32>> {
    let oracle = greedy_oracle()?;
    let model = &loaded.model;
    let enc = model.encode(&features(oracle.sequences[i].input)?, None)?;
    let stages = model.teacher_forced(&model.cross_kv(&enc), sequence)?;
    let (n, frames) = (sequence.len(), model.dims().max_source_positions);
    let heads = &loaded.weights.manifest().alignment_heads;
    let mut probs = vec![0.0f32; n * heads.len() * frames];
    for (a, [layer, head]) in heads.iter().enumerate() {
        let attn = &stages[&format!("dec_cross_attn{layer}")];
        for p in 0..n {
            let src = (head * n + p) * frames;
            let dst = (p * heads.len() + a) * frames;
            probs[dst..dst + frames].copy_from_slice(&attn[src..src + frames]);
        }
    }
    Ok(probs)
}

#[test]
fn a_captured_decode_is_the_reference_attention_of_every_fed_position() -> TestResult {
    let loaded = loaded()?;
    let manifest = loaded.weights.manifest();
    let eot = manifest.tokens.eot;
    let captured = run(loaded, true)?;
    let plain = run(loaded, false)?;
    let oracle = greedy_oracle()?;
    for (i, ((result, capture), (want, none))) in captured.iter().zip(&plain).enumerate() {
        assert_eq!(result, want, "input {i}: the capture changed the decode");
        assert!(
            none.is_none(),
            "input {i}: a window that did not ask captured"
        );
        let capture = capture
            .as_ref()
            .ok_or("a capturing window came back without it")?;
        let tokens = &result.hypotheses[0].tokens;
        assert!(
            !tokens.contains(&eot),
            "input {i}: the result holds the end"
        );
        // Every position fed: the prompt, then each token chosen and fed back. A row that chose
        // `<|endoftext|>` fed its last token; one stopped at its limit never fed its last.
        let mut sequence = oracle.sequences[i].prompt.clone();
        sequence.extend(tokens);
        let ended_on_eot = oracle.sequences[i].tokens.last() == Some(&eot);
        let fed = if ended_on_eot {
            sequence.len()
        } else {
            sequence.len() - 1
        };
        assert_eq!(capture.positions, fed, "input {i}");
        assert_eq!(capture.heads, manifest.alignment_heads.len());
        assert_eq!(capture.frames, loaded.model.dims().max_source_positions);
        let expected = reference(loaded, i, &sequence[..fed])?;
        assert_eq!(capture.values.len(), expected.len());
        let worst = capture
            .values
            .iter()
            .zip(&expected)
            .map(|(a, b)| (a - b).abs())
            .fold(0.0f32, f32::max);
        assert!(worst <= 1e-5, "input {i}: off by {worst}");
    }
    Ok(())
}

/// A decode is captured only in a lane that holds decode-capture rows (the AlignAtt lanes: an
/// aligning lane runs its alignment in passes of its own and holds none), and only for one greedy
/// window that is not also aligned.
#[test]
fn only_a_greedy_window_in_a_lane_with_capture_rows_captures() -> TestResult {
    let loaded = loaded()?;
    let oracle = greedy_oracle()?;
    let input: Arc<[f32]> = features(oracle.sequences[0].input)?.into();
    let prompt = oracle.sequences[0].prompt.clone();
    let window = |search: WindowSearch, align: Option<AlignRequest>| LaneWindow {
        input: Arc::clone(&input).into(),
        prompt: prompt.clone(),
        search,
        align,
        capture: true,
        tag: 0,
    };
    let refused = |w: LaneWindow<usize>, lane: &mut WhisperLane<_, usize>| -> TestResult<String> {
        match lane.admit(w) {
            Err(r) => match r.error {
                LaneError::Fit(m) => Ok(m),
                other => Err(format!("{other}").into()),
            },
            Ok(()) => Err("admitted".into()),
        }
    };
    let mut capturing = lane(loaded, true)?;
    let beam = refused(window(search(loaded, 2)?, None), &mut capturing)?;
    assert!(beam.contains("greedy"), "{beam}");
    let replay = AlignRequest {
        start_sequence: prompt[..prompt.len() - 1].to_vec(),
        num_frames: 3000,
    };
    let both = refused(window(search(loaded, 1)?, Some(replay)), &mut capturing)?;
    assert!(both.contains("not both"), "{both}");
    capturing
        .admit(window(search(loaded, 1)?, None))
        .map_err(|r| r.error)?;

    // No heads and no rows, and heads without rows (an aligning lane): both refuse the capture.
    let heads = loaded.weights.manifest().alignment_heads.len();
    let mut plain = lane(loaded, false)?;
    let none = refused(window(search(loaded, 1)?, None), &mut plain)?;
    assert!(none.contains("no decode-capture rows"), "{none}");
    let mut aligning = lane_of(loaded, shape(loaded, 2, false).aligning(heads))?;
    let rowless = refused(window(search(loaded, 1)?, None), &mut aligning)?;
    assert!(rowless.contains("no decode-capture rows"), "{rowless}");
    Ok(())
}
