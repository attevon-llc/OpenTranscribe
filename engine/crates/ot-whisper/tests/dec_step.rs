//! The decoder step on the lane state ([`LaneState::step`], built from the `wdec_*` references)
//! against `transformers` 5.10.4 FP32 on the synthetic Whisper (O-synth-T, plan sections 3.1
//! and 5.3), and against the host model's teacher-forced pass.
//!
//! Three windows decode in one lane, each in its own group, starting at different steps, so one
//! call holds rows at different positions. Each row is fed its window's prompt and greedy tokens
//! one position per step (teacher forcing through `tok`), and its logits at every position must
//! equal the host model's teacher-forced logits bit for bit in FP32, and `transformers`' full
//! causal pass within [`LOGITS_REL_L2`]: step by step with the cache equals the full forward.

mod common;

use common::{Loaded, TestResult, features, fixtures, greedy_oracle, loaded, logit_rules};
use ot_whisper::lane::state::flag;
use ot_whisper::parity::compare_f32;
use ot_whisper::reference::dec::{self, Rounding};
use ot_whisper::reference::dec_step::LaneState;
use ot_whisper::reference::model::HostModel;
use ot_whisper::st::MappedSafetensors;

/// Per position, the logits' relative L2 against `transformers` FP32. The host model's whole
/// `logits` stage agrees to 2e-4 (`tests/host_model.rs`); a wrong cache slot, position or
/// window gives order one.
const LOGITS_REL_L2: f64 = 1e-4;

/// The synthetic model's FP32 host reference, loaded once per test binary.
fn model() -> Result<&'static HostModel, String> {
    loaded().map(|l| &l.model)
}

/// The tokens a teacher-forced pass reads (the prompt and every greedy token but the last), and
/// the prompt's length.
fn forced(input: usize) -> TestResult<(Vec<u32>, usize)> {
    let s = greedy_oracle()?
        .sequences
        .into_iter()
        .find(|s| s.input == input)
        .ok_or("no such input")?;
    let prompt = s.prompt.len();
    let mut tokens = s.prompt;
    tokens.extend(&s.tokens);
    tokens.pop();
    Ok((tokens, prompt))
}

/// One window of the lane: its group, the step it starts at, its tokens and its expected
/// logits per position.
struct Window {
    tokens: Vec<u32>,
    prompt: usize,
    start: u32,
    host: Vec<f32>,
}

/// Steps `lane` until every window has fed all its tokens; `check(group, position, logits)`
/// sees each live row's logits.
fn run(
    model: &HostModel,
    lane: &mut LaneState,
    windows: &[Window],
    rounding: Rounding,
    mut check: impl FnMut(usize, usize, &[f32]) -> TestResult,
) -> TestResult {
    let (t, vocab) = (lane.shape.positions, model.dims().vocab_size);
    for (g, w) in windows.iter().enumerate() {
        for (j, token) in w.tokens.iter().enumerate() {
            lane.tok[g * t + j] = i32::try_from(*token)?;
        }
    }
    let last = windows
        .iter()
        .map(|w| w.start as usize + w.tokens.len())
        .max()
        .unwrap_or(0);
    for step in 0..last {
        for (g, w) in windows.iter().enumerate() {
            if step == w.start as usize {
                lane.flags[g] = flag::ACTIVE;
            }
        }
        let logits = lane.step(model, rounding);
        for (g, w) in windows.iter().enumerate() {
            if lane.flags[g] & flag::ACTIVE == 0 || lane.flags[g] & flag::DONE != 0 {
                continue;
            }
            let p = usize::try_from(lane.pos[g])?;
            check(g, p, &logits[g * vocab..(g + 1) * vocab])?;
            if p + 1 == w.tokens.len() {
                lane.flags[g] |= flag::DONE;
            }
        }
        dec::advance(&lane.flags, &mut lane.pos, t, &mut lane.step);
    }
    Ok(())
}

fn windows(model: &HostModel, lane: &mut LaneState, rounding: Rounding) -> TestResult<Vec<Window>> {
    let mut out = Vec::new();
    for (g, (input, start)) in [(1, 0), (2, 3), (3, 7)].into_iter().enumerate() {
        let enc_out = model.encode(&features(input)?, None)?;
        lane.load_window(model, &enc_out, g, rounding);
        lane.xslot[g] = i32::try_from(g)?;
        let (tokens, prompt) = forced(input)?;
        let host = model
            .teacher_forced(&model.cross_kv(&enc_out), &tokens)?
            .remove("logits")
            .ok_or("no logits stage")?;
        out.push(Window {
            tokens,
            prompt,
            start,
            host,
        });
    }
    Ok(out)
}

#[test]
fn steps_at_mixed_positions_equal_the_teacher_forced_pass_and_transformers() -> TestResult {
    let model = model()?;
    let vocab = model.dims().vocab_size;
    let oracle = MappedSafetensors::open(&fixtures().join("transformers/activations.safetensors"))?;
    let (_, want) = oracle.f32("input1.logits")?;
    let mut lane = LaneState::new(model, 3, 1, 3);
    let windows = windows(model, &mut lane, Rounding::Fp32)?;
    let mut seen = 0;
    run(
        model,
        &mut lane,
        &windows,
        Rounding::Fp32,
        |g, p, logits| {
            let host = &windows[g].host[p * vocab..(p + 1) * vocab];
            if logits != host {
                return Err(
                    format!("window {g} position {p}: logits differ from the host model").into(),
                );
            }
            if g == 0 {
                let agreement = compare_f32(logits, &want[p * vocab..(p + 1) * vocab])?;
                if agreement.rel_l2 > LOGITS_REL_L2 {
                    return Err(format!(
                        "position {p}: relative L2 {:.3e} against transformers",
                        agreement.rel_l2
                    )
                    .into());
                }
            }
            seen += 1;
            Ok(())
        },
    )?;
    let expected: usize = windows.iter().map(|w| w.tokens.len()).sum();
    assert_eq!(seen, expected, "every position of every window was checked");
    Ok(())
}

/// The greedy choice: the largest logit, ties to the lower id.
fn argmax(logits: &[f32]) -> usize {
    logits
        .iter()
        .enumerate()
        .fold((0, f32::NEG_INFINITY), |best, (i, v)| {
            if *v > best.1 { (i, *v) } else { best }
        })
        .0
}

/// Twice the worst FP16-against-FP32 logits relative L2 measured on 2026-12-05 (2.5e-2 at the
/// 38th position; median 3.3e-3; it grows with the number of positions attended). A dropped
/// term or a rounding point applied to the wrong value moves the logits by order one.
const FP16_REL_L2: f64 = 5e-2;

#[test]
fn fp16_steps_choose_the_fp32_greedy_token_at_every_decision() -> TestResult {
    let Loaded { model, weights, .. } = loaded()?;
    let rules = logit_rules(weights)?;
    let vocab = model.dims().vocab_size;
    let mut lane = LaneState::new(model, 3, 1, 3);
    let windows = windows(model, &mut lane, Rounding::Fp16)?;
    let mut worst = 0.0f64;
    run(
        model,
        &mut lane,
        &windows,
        Rounding::Fp16,
        |g, p, logits| {
            let w = &windows[g];
            let host = &w.host[p * vocab..(p + 1) * vocab];
            // Positions from the last prompt token on choose the next token, under the model's
            // suppression rules as the decoder applies them.
            if p + 1 >= w.prompt {
                let generated = &w.tokens[w.prompt..=p];
                let choose = |l: &[f32]| {
                    let mut l = l.to_vec();
                    rules.apply(generated, &mut l);
                    argmax(&l)
                };
                if choose(logits) != choose(host) {
                    return Err(
                        format!("window {g} position {p}: FP16 chooses another token").into(),
                    );
                }
            }
            worst = worst.max(compare_f32(logits, host)?.rel_l2);
            Ok(())
        },
    )?;
    eprintln!("worst FP16 logits relative L2 against FP32: {worst:.3e}");
    assert!(worst < FP16_REL_L2, "FP16 step relative L2 {worst:.3e}");
    Ok(())
}

/// A beam that continues another's hypothesis reads the shared prefix through the history table
/// (WN-6): row 1 of a group starts at position `K` with `hist[1][j] = 0` for `j < K`, no cache
/// copied, and from there its logits equal the teacher-forced pass while row 0 retires.
#[test]
fn a_row_continuing_another_rows_prefix_through_the_history_table_equals_the_forward_pass()
-> TestResult {
    const K: usize = 6;
    let model = model()?;
    let (vocab, t) = (model.dims().vocab_size, model.dims().max_target_positions);
    let mut lane = LaneState::new(model, 1, 2, 1);
    let enc_out = model.encode(&features(1)?, None)?;
    lane.load_window(model, &enc_out, 0, Rounding::Fp32);
    lane.xslot[0] = 0;
    let (tokens, _) = forced(1)?;
    let host = model
        .teacher_forced(&model.cross_kv(&enc_out), &tokens)?
        .remove("logits")
        .ok_or("no logits stage")?;
    for (j, token) in tokens.iter().enumerate() {
        lane.tok[j] = i32::try_from(*token)?;
        lane.tok[t + j] = i32::try_from(*token)?;
    }
    lane.flags[0] = flag::ACTIVE;
    let mut checked = 0;
    for step in 0..tokens.len() {
        if step == K {
            lane.flags[1] = flag::ACTIVE;
            lane.pos[1] = i32::try_from(K)?;
            lane.hist[t..t + K].fill(0);
        }
        if step == K + 2 {
            lane.flags[0] |= flag::DONE;
        }
        let logits = lane.step(model, Rounding::Fp32);
        if lane.flags[1] & flag::ACTIVE != 0 {
            let p = usize::try_from(lane.pos[1])?;
            if logits[vocab..2 * vocab] != host[p * vocab..(p + 1) * vocab] {
                return Err(format!("row 1 at position {p}: logits differ").into());
            }
            checked += 1;
        }
        dec::advance(&lane.flags, &mut lane.pos, t, &mut lane.step);
    }
    assert_eq!(checked, tokens.len() - K);
    Ok(())
}
