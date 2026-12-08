//! The decode lane (LN-C2) on the synthetic Whisper of O-synth-T, through the FP32 host
//! reference device: the real decoder step, with self-attention read through the history table.
//!
//! - Greedy tokens decoded in a refilling lane equal `transformers`' (the oracle) and the solo
//!   host decode.
//! - Beam 5 in a lane equals LN-C3's host reference (`decode_window`) bit for bit, and the
//!   results do not depend on the group count (`G = 1` and `G = 8`) or the arrival order: the
//!   host side of the determinism rows of plan section 3.2.
//! - Language detection (`ot_whisper::lid`): the window's one token is the arg-max of the
//!   language logits after `<|startoftranscript|>` and its probability their soft-max,
//!   CTranslate2's `detect_language`.

mod common;

use std::sync::{Arc, OnceLock};

use common::{Loaded, TestResult, features, greedy_oracle, loaded, logit_rules};
use ot_whisper::lane::host::{EncodeMemo, HostLane, ModelStepper};
use ot_whisper::lane::{LaneConfig, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane};
use ot_whisper::lid::{
    language_code, language_prompt, language_rules, language_search, probability,
};
use ot_whisper::reference::search::{
    Arithmetic, Strategy, WindowResult, WindowSearch, plan_window,
};
use ot_whisper::step::{WindowDecoder, WindowInput};

/// One oracle input: its features and prompt.
type Input = (Arc<[f32]>, Vec<u32>);

/// The eight oracle inputs.
fn inputs() -> TestResult<Vec<Input>> {
    greedy_oracle()?
        .sequences
        .into_iter()
        .map(|s| Ok((Arc::from(features(s.input)?), s.prompt)))
        .collect()
}

fn memo() -> Arc<EncodeMemo> {
    static MEMO: OnceLock<Arc<EncodeMemo>> = OnceLock::new();
    Arc::clone(MEMO.get_or_init(Arc::default))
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

/// Decodes `order` of `inputs` in a lane of `groups × width` rows, admitting as groups free up;
/// results by input index.
fn run_lane(
    loaded: &Loaded,
    inputs: &[Input],
    search: &WindowSearch,
    order: &[usize],
    (groups, width): (usize, usize),
) -> TestResult<Vec<WindowResult>> {
    let dims = loaded.model.dims();
    let shape = LaneShape {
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
    let rules = LaneRules::of(&search.rules);
    let stepper = ModelStepper::new(&loaded.model, shape.rows(), shape.positions).with_memo(memo());
    let config = LaneConfig {
        steps_per_check: 8,
        rules: rules.clone(),
    };
    let mut lane = WhisperLane::new(HostLane::new(stepper, shape, rules), config)?;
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

/// The host reference's solo decode of every input.
fn solo(loaded: &Loaded, inputs: &[Input], search: &WindowSearch) -> TestResult<Vec<WindowResult>> {
    let windows: Vec<WindowInput<'_>> = inputs
        .iter()
        .map(|(f, p)| WindowInput {
            features: f,
            prompt: p,
        })
        .collect();
    Ok((&loaded.model).decode(&windows, search)?)
}

#[test]
fn greedy_tokens_in_a_refilling_lane_equal_transformers_and_the_solo_decode() -> TestResult {
    let loaded = loaded()?;
    let inputs = inputs()?;
    // A 4-token prompt and 80 new tokens give CTranslate2's limit of 42 steps, past the
    // oracle's 40.
    let search = search(loaded, 1, 80)?;
    let order: Vec<usize> = (0..inputs.len()).rev().collect();
    let lane = run_lane(loaded, &inputs, &search, &order, (3, 1))?;
    assert_eq!(lane, solo(loaded, &inputs, &search)?);
    let eot = loaded.weights.manifest().tokens.eot;
    for (sequence, result) in greedy_oracle()?.sequences.iter().zip(&lane) {
        let ours = &result.hypotheses[0].tokens;
        let want = match sequence.tokens.split_last() {
            Some((last, rest)) if *last == eot => rest,
            _ => sequence.tokens.as_slice(),
        };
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
fn beam_5_in_a_lane_equals_the_host_reference_at_any_group_count_and_order() -> TestResult {
    let loaded = loaded()?;
    let inputs = inputs()?;
    let search = search(loaded, 5, 24)?;
    let want = solo(loaded, &inputs, &search)?;
    let forward: Vec<usize> = (0..inputs.len()).collect();
    let shuffled = [5, 2, 7, 0, 3, 6, 1, 4];
    for (groups, order) in [(1, &forward[..]), (8, &forward[..]), (3, &shuffled[..])] {
        let got = run_lane(loaded, &inputs, &search, order, (groups, 5))?;
        assert_eq!(got, want, "G = {groups}, order {order:?}");
    }
    Ok(())
}

#[test]
fn a_detection_window_runs_without_timestamp_rules_for_one_step() -> TestResult {
    let manifest = loaded()?.weights.manifest();
    let rules = language_rules(manifest, Arithmetic::F32)?;
    let plan = plan_window(&language_prompt(manifest), &language_search(&rules))?;
    assert!(
        !plan.layout.timestamps,
        "timestamp rules would force a timestamp first"
    );
    assert_eq!(plan.rules.timestamps, None);
    assert_eq!(plan.step_limit, 1);
    Ok(())
}

#[test]
fn the_lane_picks_the_most_likely_language_with_its_soft_max_probability() -> TestResult {
    let loaded = loaded()?;
    let (model, manifest) = (&loaded.model, loaded.weights.manifest());
    let dims = model.dims();
    let rules = language_rules(manifest, Arithmetic::F32)?;
    assert_eq!(rules.special, logit_rules(&loaded.weights)?.special);
    let search = language_search(&rules);
    let shape = LaneShape {
        groups: 1,
        width: 1,
        positions: dims.max_target_positions,
        layers: dims.decoder_layers,
        d_model: dims.d_model,
        capture_heads: 0,
        frames: dims.max_source_positions,
        replay_rows: 0,
        patience: 1.0,
    };
    let stepper = ModelStepper::new(model, shape.rows(), shape.positions);
    let config = LaneConfig {
        steps_per_check: 8,
        rules: rules.clone(),
    };
    let mut lane = WhisperLane::new(HostLane::new(stepper, shape, rules), config)?;
    for input in greedy_oracle()?.sequences.iter().map(|s| s.input) {
        let feats = features(input)?;
        // The oracle: the logits after <|startoftranscript|>, soft-maxed over the languages.
        let enc = model.encode(&feats, None)?;
        let xkv = model.cross_kv(&enc);
        let mut cache = model.new_cache();
        let logits = model.step(&mut cache, &xkv, manifest.tokens.sot)?.logits;
        let langs: Vec<(u32, f64)> = manifest
            .languages
            .values()
            .map(|id| (*id, f64::from(logits[*id as usize])))
            .collect();
        let max = langs
            .iter()
            .map(|(_, l)| *l)
            .fold(f64::NEG_INFINITY, f64::max);
        let sum: f64 = langs.iter().map(|(_, l)| (l - max).exp()).sum();
        let (best, best_logit) = langs
            .iter()
            .copied()
            .fold((0, f64::NEG_INFINITY), |a, b| if b.1 > a.1 { b } else { a });
        let want_p = (best_logit - max).exp() / sum;

        let window = LaneWindow {
            input: Arc::<[f32]>::from(feats).into(),
            prompt: language_prompt(manifest),
            search: search.clone(),
            align: None,
            capture: false,
            tag: input,
        };
        lane.admit(window).map_err(|r| r.error)?;
        let mut got = None;
        while got.is_none() {
            got = lane.advance(&mut OpenGate)?.finished.into_iter().next();
        }
        let result = got.ok_or("no result")?.result?;
        let hyp = &result.hypotheses[0];
        assert_eq!(hyp.tokens, vec![best], "input {input}");
        assert!(language_code(manifest, best).is_some());
        let p = f64::from(probability(hyp.score));
        assert!((p - want_p).abs() < 1e-4, "input {input}: {p} vs {want_p}");
    }
    Ok(())
}
