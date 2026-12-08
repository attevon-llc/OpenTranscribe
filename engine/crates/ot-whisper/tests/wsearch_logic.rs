//! The decisions of the `wsearch` kernels, run on a CPU against the host reference
//! (`ot_whisper::reference::search`, LN-C3) and its recorded CTranslate2 4.8.4 runs.
//!
//! The kernels call the plain functions of `engine/kernels/ot-whisper-kernels/src/wsearch/pure/`;
//! this test includes the same files, so what is checked here is what the device runs, short of
//! the parallel reads and writes (those are the kernel leg's, `kernels::leg::search`):
//!
//! - the per-thread top lists and their block-wide merge equal a stable sort of the row;
//! - the logit rules composed from the kernel's pieces, in the kernel's order, equal
//!   `LogitRules::apply` bit for bit, under FP32 and FP16 arithmetic;
//! - the Philox draws and the Gumbel choice equal `reference::search::sample`;
//! - greedy and beam windows decided by the kernel's logic replay every deterministic recorded
//!   CTranslate2 case (tokens equal, scores within 1e-4), and equal the reference's own decode
//!   under FP16 arithmetic.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers outside #[test] fns: any failure must fail the test"
)]
#![expect(
    unreachable_pub,
    clippy::derive_partial_eq_without_eq,
    reason = "the modules below are the kernel crate's own source files, included by #[path]; \
              their `pub` items and derives are that crate's, and `cargo xtask kernels check` pins \
              their text"
)]

#[path = "../../../kernels/ot-whisper-kernels/src/wsearch/pure/beam.rs"]
mod beam;
#[path = "../../../kernels/ot-whisper-kernels/src/wsearch/pure/philox.rs"]
mod philox;
#[path = "../../../kernels/ot-whisper-kernels/src/wsearch/pure/rank.rs"]
mod rank;
#[path = "../../../kernels/ot-whisper-kernels/src/wsearch/pure/rules.rs"]
mod rules;

mod support;

use ot_whisper::reference::search::{
    Arithmetic, LogitRules, LogitSource, SampleKey, Strategy, WindowSearch, decode_window,
    gumbel_choice, philox4x32_10, prompt_layout,
};
use ot_whisper::search::{Hypothesis, best_first, final_score, step_limit};
use rank::{MAX_K, Ranked};
use support::{Rng, goldens};

/// Threads of a search block (`wsearch_logsoftmax_topk`'s `TOPK_THREADS`).
const THREADS: usize = 256;

/// Lanes of a warp.
const LANES: usize = 32;

/// `k` rounds of the best head over `lists`, each list advancing when its head is taken: the
/// merge the topk kernel runs per warp (over its lanes' lists) and then over the warps' lists.
fn merge_heads(lists: &[Vec<Ranked>], k: usize) -> Vec<Ranked> {
    let mut heads = vec![0usize; lists.len()];
    (0..k)
        .map(|_| {
            let (t, best) = lists
                .iter()
                .enumerate()
                .map(|(t, list)| (t, list.get(heads[t]).copied().unwrap_or(Ranked::EMPTY)))
                .reduce(|a, b| if rank::before(b.1, a.1) { b } else { a })
                .unwrap();
            heads[t] += 1;
            best
        })
        .collect()
}

/// The top `k` of `keys` as the topk kernel finds them: a sorted list per thread over a strided
/// slice, then each warp's best `k` of its lanes' lists, then the best `k` of the warps' lists.
fn block_top(keys: &[f32], k: usize) -> Vec<Ranked> {
    let lists: Vec<Vec<Ranked>> = (0..THREADS)
        .map(|t| {
            let mut list = [Ranked::EMPTY; MAX_K];
            let mut len = 0;
            for (i, key) in keys.iter().enumerate().skip(t).step_by(THREADS) {
                let id = u32::try_from(i).unwrap();
                len = rank::insert(&mut list, len, k, Ranked { key: *key, id });
            }
            list[..len].to_vec()
        })
        .collect();
    let warps: Vec<Vec<Ranked>> = lists
        .chunks(LANES)
        .map(|lanes| merge_heads(lanes, k))
        .collect();
    merge_heads(&warps, k)
}

/// The arg-max the choosing kernels find: each thread's best, then the block's.
fn block_best(values: &[f32]) -> u32 {
    (0..THREADS)
        .map(|t| {
            values
                .iter()
                .enumerate()
                .skip(t)
                .step_by(THREADS)
                .fold(Ranked::EMPTY, |acc, (i, v)| {
                    rank::best(
                        acc,
                        Ranked {
                            key: *v,
                            id: u32::try_from(i).unwrap(),
                        },
                    )
                })
        })
        .fold(Ranked::EMPTY, rank::best)
        .id
}

#[test]
fn block_top_lists_equal_a_stable_sort_with_ties_to_the_lower_id() {
    let mut rng = Rng(7);
    for (n, k) in [(51_866, 16), (51_866, 10), (2_048, 4), (300, 2), (17, 16)] {
        // Few distinct values, so most keys tie.
        let keys: Vec<f32> = (0..n)
            .map(|_| f32::from(rng.below(40) as u8) * -0.25)
            .collect();
        let mut sorted: Vec<(usize, f32)> = keys.iter().copied().enumerate().collect();
        sorted.sort_by(|a, b| b.1.total_cmp(&a.1));
        let want: Vec<u32> = sorted
            .iter()
            .take(k)
            .map(|(i, _)| u32::try_from(*i).unwrap())
            .collect();
        let got: Vec<u32> = block_top(&keys, k).iter().map(|r| r.id).collect();
        assert_eq!(got, want, "n {n}, k {k}");
        assert_eq!(block_best(&keys), want[0]);
    }
}

/// `LogitRules::apply` composed from the kernel's pieces in the kernel's order.
fn kernel_rules(rules: &LogitRules, generated: &[u32], logits: &mut [f32]) {
    let a = rules.arithmetic;
    let s = rules.special;
    for x in logits.iter_mut() {
        *x = a.round(*x);
    }
    if rules.repetition_penalty != 1.0 && !generated.is_empty() {
        let penalty = a.round(rules.repetition_penalty);
        let orig: Vec<f32> = generated.iter().map(|t| logits[*t as usize]).collect();
        for (t, o) in generated.iter().zip(orig) {
            logits[*t as usize] = a.round(rules::penalised(o, penalty));
        }
    }
    let off = a.disabled();
    let len = generated.len();
    for start in 0..len {
        if let Some(id) = rules::ngram_ban(len, rules.no_repeat_ngram_size, start, |j| generated[j])
        {
            logits[id as usize] = off;
        }
    }
    for id in &rules.suppress {
        logits[*id as usize] = off;
    }
    if generated.is_empty() {
        for id in &rules.suppress_begin {
            logits[*id as usize] = off;
        }
    }
    let Some(max_initial) = rules.timestamps else {
        return;
    };
    let special = rules::Special {
        eot: s.eot,
        no_speech: s.no_speech,
        no_timestamps: s.no_timestamps,
        timestamp_begin: s.timestamp_begin,
        timestamp_end: s.timestamp_end,
    };
    let (last, penultimate) = match generated {
        [] => (0, 0),
        [one] => (*one, *one),
        [.., p, l] => (*l, *p),
    };
    let previous = generated
        .iter()
        .rev()
        .copied()
        .find(|t| *t >= s.timestamp_begin);
    let plan = rules::timestamp_plan(special, len, last, penultimate, previous, max_initial);
    for (start, end) in &plan.bans[..plan.count] {
        for x in logits.iter_mut().take(*end as usize).skip(*start as usize) {
            *x = off;
        }
    }
    if plan.check_mass {
        let lp = rules.log_softmax(logits);
        let split = s.timestamp_begin as usize;
        let text_max = lp[..split]
            .iter()
            .copied()
            .fold(f32::NEG_INFINITY, f32::max);
        let ts_max = lp[split..]
            .iter()
            .copied()
            .fold(f32::NEG_INFINITY, f32::max);
        let ts_sum: f32 = lp[split..].iter().map(|x| (x - ts_max).exp()).sum();
        if rules::timestamp_mass_wins(text_max, ts_max, ts_sum) {
            logits[..split].fill(off);
        }
    }
}

#[test]
fn the_kernels_rules_equal_the_reference_bit_for_bit() {
    let goldens = goldens();
    let mut rng = Rng(11);
    let mut checked = 0;
    for arithmetic in [Arithmetic::F32, Arithmetic::F16] {
        for case in goldens.cases().filter(|(_, c)| c.options.beam_size == 1) {
            let (model, case) = case;
            let mut rules = goldens.rules(&case.options, arithmetic).unwrap();
            rules.timestamps = prompt_layout(&case.prompt, &rules)
                .unwrap()
                .timestamps
                .then_some(case.options.max_initial_timestamp_index);
            let tokens = &case.sequences[0];
            // Every prefix of the recorded sequence, plus random repetition penalties and n-gram
            // sizes so the value-changing and banning rules all fire.
            for cut in 0..=tokens.len().min(24) {
                rules.repetition_penalty = [1.0, 1.3, 0.8][rng.below(3)];
                rules.no_repeat_ngram_size = rng.below(4);
                let last = tokens[..cut]
                    .last()
                    .copied()
                    .unwrap_or(*case.prompt.last().unwrap());
                let mut want = goldens.source(model).row(last).to_vec();
                for x in &mut want {
                    *x += (rng.below(1000) as f32 - 500.0) * 1e-3;
                }
                let mut got = want.clone();
                rules.apply(&tokens[..cut], &mut want);
                kernel_rules(&rules, &tokens[..cut], &mut got);
                let same = got
                    .iter()
                    .zip(&want)
                    .all(|(a, b)| a.to_bits() == b.to_bits());
                assert!(same, "{model} prompt {:?} cut {cut} {rules:?}", case.prompt);
                checked += 1;
            }
        }
    }
    assert!(checked > 1000, "{checked}");
}

#[test]
fn philox_and_the_gumbel_choice_equal_the_reference() {
    let mut rng = Rng(3);
    for _ in 0..2_000 {
        let counter = [rng.word(), rng.word(), rng.word(), rng.word()];
        let key = [rng.word(), rng.word()];
        assert_eq!(
            philox::philox4x32_10(counter, key),
            philox4x32_10(counter, key)
        );
    }
    for trial in 0..200u32 {
        let seed = u64::from(rng.word()) << 32 | u64::from(rng.word());
        let host = SampleKey {
            seed,
            window: trial,
            row: trial % 5,
        };
        let device = philox::DrawKey {
            seed_lo: u32::try_from(seed & 0xFFFF_FFFF).unwrap(),
            seed_hi: u32::try_from(seed >> 32).unwrap(),
            window: trial,
            row: trial % 5,
        };
        let step = rng.word() % 448;
        let log_probs: Vec<f32> = (0..2_048)
            .map(|_| -(rng.below(5_000) as f32) * 3e-3)
            .collect();
        let temperature = [0.2f32, 0.6, 1.0][rng.below(3)];
        for arithmetic in [Arithmetic::F32, Arithmetic::F16] {
            let round = |x: f32| arithmetic.round(x);
            let inverse = round(1.0 / temperature);
            let values: Vec<f32> = (0..log_probs.len())
                .map(|i| {
                    let word = device.words(step, u32::try_from(i / 4).unwrap())[i % 4];
                    let u = philox::uniform(word);
                    assert_eq!(u, host.uniform(step, u32::try_from(i).unwrap()));
                    philox::tempered(log_probs[i], inverse, philox::gumbel(u), round)
                })
                .collect();
            let want = gumbel_choice(&log_probs, temperature, host, step, round);
            assert_eq!(block_best(&values), want, "trial {trial}");
        }
    }
}

/// A window decided as the kernels decide it, from the reference's processed log
/// probabilities: [`block_best`] for a greedy row, [`block_top`], `merge`, `decide` and `store`
/// for a beam group.
fn kernel_window(
    source: &mut impl LogitSource,
    prompt: &[u32],
    search: &WindowSearch,
) -> Vec<Hypothesis> {
    let mut rules = search.rules.clone();
    rules.timestamps = prompt_layout(prompt, &rules)
        .unwrap()
        .timestamps
        .then_some(search.max_initial_timestamp_index);
    let limit = step_limit(prompt.len(), search.max_new_tokens).unwrap();
    let a = rules.arithmetic;
    let eot = rules.special.eot;
    let mut log_probs = |tokens: &[u32]| {
        let full: Vec<u32> = prompt.iter().chain(tokens).copied().collect();
        let mut logits = source.logits(&full);
        rules.apply(tokens, &mut logits);
        rules.log_softmax(&logits)
    };
    let Strategy::Beam { width, patience } = search.strategy else {
        panic!("deterministic cases only");
    };
    if width == 1 {
        let (mut tokens, mut score) = (Vec::new(), 0.0f32);
        loop {
            let step = tokens.len();
            let lp = log_probs(&tokens);
            let token = block_best(&lp);
            score += lp[token as usize];
            if token != eot {
                tokens.push(token);
            }
            if token == eot || step + 1 == limit {
                let len = tokens.len();
                return vec![Hypothesis {
                    tokens,
                    score: final_score(score, len, search.length_penalty),
                }];
            }
        }
    }
    let candidates = u32::try_from((width as f32 * patience).round() as usize).unwrap();
    let params = beam::BeamParams {
        width,
        candidates,
        num_hypotheses: u32::try_from(search.num_hypotheses).unwrap(),
        step_limit: u32::try_from(limit).unwrap(),
        eot,
        early_exit: search.length_penalty == 0.0,
    };
    let cap = candidates as usize + width - 1;
    let mut counters = beam::Counters::default();
    let mut alive: Vec<(Vec<u32>, f32)> = vec![(Vec::new(), 0.0)];
    let mut kept: Vec<(Vec<u32>, f32)> = Vec::new();
    for step in 0.. {
        let lists: Vec<Vec<Ranked>> = alive
            .iter()
            .map(|(tokens, score)| {
                let keys: Vec<f32> = log_probs(tokens)
                    .iter()
                    .map(|lp| a.round(score + lp))
                    .collect();
                block_top(&keys, 2 * width)
            })
            .collect();
        let cands = beam::merge(alive.len(), 2 * width, |b, i| lists[b][i]);
        let d = beam::decide(&params, &mut counters, step, &cands);
        for f in &d.finished[..d.n_finished] {
            let mut tokens = alive[f.beam as usize].0.clone();
            if f.token != beam::NO_TOKEN {
                tokens.push(f.token);
            }
            let scores: Vec<f32> = kept.iter().map(|k| k.1).collect();
            match beam::store(&scores, cap, f.score, params.early_exit) {
                beam::Store::Append(slot) => {
                    assert_eq!(slot, kept.len());
                    kept.push((tokens, f.score));
                }
                beam::Store::Replace(worst) => {
                    kept.remove(worst);
                    kept.push((tokens, f.score));
                }
                beam::Store::Drop => {}
            }
        }
        if d.done {
            break;
        }
        alive = d.next[..width]
            .iter()
            .map(|c| {
                let mut tokens = alive[c.beam as usize].0.clone();
                tokens.push(c.token);
                (tokens, c.score)
            })
            .collect();
    }
    let finished = kept
        .into_iter()
        .map(|(tokens, score)| Hypothesis {
            score: final_score(score, tokens.len(), search.length_penalty),
            tokens,
        })
        .collect();
    best_first(finished, search.num_hypotheses)
}

#[test]
fn kernel_decisions_replay_every_recorded_ctranslate2_case() {
    let goldens = goldens();
    let mut checked = 0;
    let mut failures = Vec::new();
    for (model, case) in goldens.cases() {
        let search = goldens.search(case, Arithmetic::F32).unwrap();
        let got = kernel_window(&mut goldens.source(model), &case.prompt, &search);
        let tokens: Vec<Vec<u32>> = got.iter().map(|h| h.tokens.clone()).collect();
        let close = got
            .iter()
            .zip(&case.scores)
            .all(|(h, s)| (h.score - s).abs() <= 1e-4);
        if tokens != case.sequences || !close {
            failures.push(format!(
                "{model} {:?}: want {:?} {:?}, got {tokens:?}",
                case.options, case.sequences, case.scores
            ));
        }
        checked += 1;
    }
    assert_eq!(checked, 352);
    assert!(
        failures.is_empty(),
        "{} differ:\n{}",
        failures.len(),
        failures.join("\n")
    );
}

#[test]
fn kernel_decisions_equal_the_reference_under_fp16() {
    let goldens = goldens();
    for (model, case) in goldens.cases() {
        let search = goldens.search(case, Arithmetic::F16).unwrap();
        let got = kernel_window(&mut goldens.source(model), &case.prompt, &search);
        let want = decode_window(&mut goldens.source(model), &case.prompt, &search).unwrap();
        assert_eq!(got, want.hypotheses, "{model} {:?}", case.options);
    }
}

#[test]
fn the_store_keeps_the_best_and_drops_the_latest_of_equal_worst() {
    use beam::{Store, store};
    assert_eq!(store(&[-1.0, -2.0], 3, -5.0, false), Store::Append(2));
    assert_eq!(store(&[-1.0, -2.0, -3.0], 3, -0.5, false), Store::Drop);
    assert_eq!(store(&[-1.0, -2.0, -3.0], 3, -0.5, true), Store::Replace(2));
    assert_eq!(store(&[-3.0, -1.0, -3.0], 3, -0.5, true), Store::Replace(2));
    assert_eq!(store(&[-3.0, -1.0, -2.0], 3, -3.0, true), Store::Drop);
}

#[test]
fn kernel_decisions_equal_the_reference_beam_group_when_end_tokens_crowd_the_top() {
    use ot_whisper::reference::search::{BeamGroup, BeamParams};
    let mut rng = Rng(19);
    for trial in 0..3_000 {
        let width = 2 + rng.below(4);
        let patience = [1.0f32, 1.5, 2.0][rng.below(3)];
        let length_penalty = [0.0f32, 1.0][rng.below(2)];
        let arithmetic = [Arithmetic::F32, Arithmetic::F16][rng.below(2)];
        let max_candidates = BeamParams::max_candidates(width, patience);
        let reference = BeamParams {
            width,
            max_candidates,
            length_penalty,
            num_hypotheses: 1 + rng.below(max_candidates),
            step_limit: 2 + rng.below(8),
            eot: 0,
            arithmetic,
        };
        let params = beam::BeamParams {
            width,
            candidates: u32::try_from(max_candidates).unwrap(),
            num_hypotheses: u32::try_from(reference.num_hypotheses).unwrap(),
            step_limit: u32::try_from(reference.step_limit).unwrap(),
            eot: 0,
            early_exit: length_penalty == 0.0,
        };
        let mut group = BeamGroup::new(reference);
        let mut counters = beam::Counters::default();
        let mut scores = vec![0.0f32];
        for step in 0.. {
            // Eight tokens, the end token (0) usually among the best of every beam.
            let lps: Vec<Vec<f32>> = scores
                .iter()
                .map(|_| {
                    (0..8)
                        .map(|t| {
                            let bonus = if t == 0 { 2.0 } else { 0.0 };
                            arithmetic.round(-(rng.below(12) as f32) * 0.5 + bonus - 3.0)
                        })
                        .collect()
                })
                .collect();
            let lists: Vec<Vec<Ranked>> = scores
                .iter()
                .zip(&lps)
                .map(|(s, lp)| {
                    let keys: Vec<f32> = lp.iter().map(|x| arithmetic.round(s + x)).collect();
                    block_top(&keys, 2 * width)
                })
                .collect();
            let cands = beam::merge(scores.len(), 2 * width, |b, i| lists[b][i]);
            let d = beam::decide(&params, &mut counters, step, &cands);
            let done = group.advance(&lps);
            assert_eq!(d.done, done, "trial {trial} step {step}");
            if done {
                break;
            }
            let want: Vec<f32> = group.alive().iter().map(|b| b.score).collect();
            let want_last: Vec<u32> = group
                .alive()
                .iter()
                .map(|b| *b.tokens.last().unwrap())
                .collect();
            let got_last: Vec<u32> = d.next[..width].iter().map(|c| c.token).collect();
            scores = d.next[..width].iter().map(|c| c.score).collect();
            assert_eq!(
                (&scores, &got_last),
                (&want, &want_last),
                "trial {trial} step {step}"
            );
        }
    }
}
