//! The search reference replays recorded CTranslate2 4.8.4 runs (CPU, float32) exactly.
//!
//! Fixture: `tests/fixtures/ct2_search.json`, written by
//! `scripts/bench/wn_oracle/search_semantics_ct2.py`. Its tiny Whisper's logits depend only on the
//! last input token, so they are a table and the reference can be fed CTranslate2's own values.
//! Every deterministic case must give the same token sequences, and scores and no-speech
//! probabilities within 1e-4 ("Search semantics"). Sampled cases cannot be
//! replayed draw for draw; for them the recorded tokens are re-scored by teacher forcing.
//!
//! The same cases then run through the decode lane on the host reference device, in
//! random orders and group counts, and must equal their solo decode bit for bit: the lane keeps
//! the host reference's semantics while it refills groups and reorders beams through its history table.

use std::collections::BTreeMap;

use std::sync::Arc;

use ot_whisper::lane::host::{HostLane, RowStepper};
use ot_whisper::lane::{
    LaneConfig, LaneError, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane,
};
use ot_whisper::reference::search::{
    Arithmetic, LogitRules, LogitSource, Strategy, WindowResult, WindowSearch, decode_window,
    prompt_layout,
};
use ot_whisper::search::step_limit;
use ot_whisper::vocab::SpecialTokens;
use proptest::prelude::{Just, ProptestConfig, TestCaseError, prop_assert_eq, proptest};
use proptest::strategy::Strategy as _;
use serde::Deserialize;

type TestResult<T = ()> = Result<T, Box<dyn std::error::Error>>;

#[derive(Deserialize)]
struct Fixture {
    special: Special,
    suppress_ids: Vec<u32>,
    suppress_ids_begin: Vec<u32>,
    models: BTreeMap<String, Model>,
}

#[derive(Deserialize)]
struct Special {
    eot: u32,
    sot: u32,
    no_speech: u32,
    no_timestamps: u32,
    vocab_size: u32,
}

#[derive(Deserialize)]
struct Model {
    logits: Vec<String>,
    cases: Vec<Case>,
    sampled: Vec<Case>,
}

#[derive(Deserialize, Debug)]
struct Case {
    prompt: Vec<u32>,
    options: Options,
    sequences: Vec<Vec<u32>>,
    scores: Vec<f32>,
    no_speech_prob: f32,
}

#[derive(Deserialize, Debug)]
struct Options {
    beam_size: usize,
    max_length: u32,
    #[serde(default = "one")]
    length_penalty: f32,
    #[serde(default = "one")]
    patience: f32,
    #[serde(default = "one")]
    repetition_penalty: f32,
    #[serde(default)]
    no_repeat_ngram_size: usize,
    #[serde(default = "yes")]
    suppress_blank: bool,
    #[serde(default = "default_suppress")]
    suppress_tokens: Vec<i64>,
    #[serde(default = "fifty")]
    max_initial_timestamp_index: u32,
    #[serde(default = "one_usize")]
    num_hypotheses: usize,
}

fn one() -> f32 {
    1.0
}
fn one_usize() -> usize {
    1
}
fn yes() -> bool {
    true
}
fn fifty() -> u32 {
    50
}
fn default_suppress() -> Vec<i64> {
    vec![-1]
}

/// The recorded logits table: row `x` is what follows input token `x`.
struct Table(Vec<Vec<f32>>);

impl LogitSource for Table {
    fn logits(&mut self, tokens: &[u32]) -> Vec<f32> {
        // An unknown token yields no logits, which fails the comparison loudly.
        tokens
            .last()
            .and_then(|t| self.0.get(*t as usize))
            .cloned()
            .unwrap_or_default()
    }
}

fn table(rows: &[String]) -> TestResult<Table> {
    let mut table = Vec::with_capacity(rows.len());
    for hex in rows {
        let mut row = Vec::with_capacity(hex.len() / 8);
        for i in (0..hex.len()).step_by(8) {
            let bits = u32::from_str_radix(&hex[i..i + 8], 16)?;
            row.push(f32::from_le_bytes(bits.to_be_bytes()));
        }
        table.push(row);
    }
    Ok(Table(table))
}

fn fixture() -> TestResult<Fixture> {
    Ok(serde_json::from_str(include_str!(
        "fixtures/ct2_search.json"
    ))?)
}

/// CTranslate2's `generate` maps `-1` to the model's `suppress_ids` (`whisper.cc:309-316`).
fn rules(fixture: &Fixture, options: &Options) -> TestResult<LogitRules> {
    let s = &fixture.special;
    let mut suppress = Vec::new();
    for id in &options.suppress_tokens {
        match u32::try_from(*id) {
            Ok(id) => suppress.push(id),
            Err(_) if *id == -1 => suppress.extend(&fixture.suppress_ids),
            Err(_) => {}
        }
    }
    Ok(LogitRules {
        special: SpecialTokens::new(s.eot, s.sot, s.no_speech, s.no_timestamps, s.vocab_size)?,
        suppress,
        suppress_begin: if options.suppress_blank {
            fixture.suppress_ids_begin.clone()
        } else {
            Vec::new()
        },
        repetition_penalty: options.repetition_penalty,
        no_repeat_ngram_size: options.no_repeat_ngram_size,
        timestamps: None,
        arithmetic: Arithmetic::F32,
    })
}

/// faster-whisper passes `max_length` as the total; the reference takes new tokens.
fn max_new_tokens(case: &Case) -> Option<u32> {
    let prompt = u32::try_from(case.prompt.len()).ok()?;
    (case.options.max_length != 448).then(|| case.options.max_length - prompt)
}

/// The case's search as faster-whisper hands it to CTranslate2.
fn search(fixture: &Fixture, case: &Case) -> TestResult<WindowSearch> {
    let o = &case.options;
    Ok(WindowSearch {
        rules: rules(fixture, o)?,
        strategy: Strategy::Beam {
            width: o.beam_size,
            patience: o.patience,
        },
        length_penalty: o.length_penalty,
        max_new_tokens: max_new_tokens(case),
        max_initial_timestamp_index: o.max_initial_timestamp_index,
        num_hypotheses: o.num_hypotheses,
        detect_language: false,
    })
}

#[test]
fn deterministic_runs_match_ctranslate2() -> TestResult {
    let fixture = fixture()?;
    let mut checked = 0;
    let mut failures = Vec::new();
    for (name, model) in &fixture.models {
        let mut source = table(&model.logits)?;
        for (index, case) in model.cases.iter().enumerate() {
            let o = &case.options;
            let search = search(&fixture, case)?;
            let result = decode_window(&mut source, &case.prompt, &search)?;
            let got: Vec<Vec<u32>> = result.hypotheses.iter().map(|h| h.tokens.clone()).collect();
            let scores_close = result
                .hypotheses
                .iter()
                .zip(&case.scores)
                .all(|(h, want)| (h.score - want).abs() <= 1e-4);
            let nsp_close = (result.no_speech_prob - case.no_speech_prob).abs() <= 1e-4;
            if got != case.sequences || !scores_close || !nsp_close {
                failures.push(format!(
                    "{name}#{index} {o:?}\n  want {:?} {:?} nsp {}\n  got  {got:?} {:?} nsp {}",
                    case.sequences,
                    case.scores,
                    case.no_speech_prob,
                    result
                        .hypotheses
                        .iter()
                        .map(|h| h.score)
                        .collect::<Vec<_>>(),
                    result.no_speech_prob
                ));
            }
            checked += 1;
        }
    }
    assert_eq!(checked, 352);
    assert!(
        failures.is_empty(),
        "{} of {checked} differ:\n{}",
        failures.len(),
        failures.join("\n")
    );
    Ok(())
}

/// Teacher-forced score of a token sequence under the rules: what CTranslate2 adds up for a
/// sampled row (untempered log probabilities, end token included).
fn forced_score(
    source: &mut Table,
    prompt: &[u32],
    tokens: &[u32],
    rules: &LogitRules,
    limit: usize,
) -> f32 {
    let mut generated: Vec<u32> = Vec::new();
    let mut score = 0.0f32;
    let mut forced: Vec<u32> = tokens.to_vec();
    if forced.len() < limit {
        forced.push(rules.special.eot);
    }
    for token in forced {
        let sequence: Vec<u32> = prompt.iter().chain(&generated).copied().collect();
        let mut logits = source.logits(&sequence);
        rules.apply(&generated, &mut logits);
        score += rules.log_softmax(&logits)[token as usize];
        generated.push(token);
    }
    score
}

#[test]
fn sampled_runs_score_untempered_log_probabilities() -> TestResult {
    let fixture = fixture()?;
    let mut checked = 0;
    for (name, model) in &fixture.models {
        let mut source = table(&model.logits)?;
        for case in &model.sampled {
            let mut rules = rules(&fixture, &case.options)?;
            let layout = prompt_layout(&case.prompt, &rules)?;
            rules.timestamps = layout
                .timestamps
                .then_some(case.options.max_initial_timestamp_index);
            let limit = step_limit(case.prompt.len(), max_new_tokens(case))?;
            assert_eq!(case.sequences.len(), case.options.num_hypotheses);
            for (tokens, want) in case.sequences.iter().zip(&case.scores) {
                let sum = forced_score(&mut source, &case.prompt, tokens, &rules, limit);
                let score =
                    ot_whisper::search::final_score(sum, tokens.len(), case.options.length_penalty);
                assert!(
                    (score - want).abs() <= 1e-4,
                    "{name} {case:?}: {score} vs {want}"
                );
                checked += 1;
            }
        }
    }
    assert!(checked >= 32, "{checked}");
    Ok(())
}

/// The recorded table as the decoder step of a host lane (its logits ignore the history).
struct TableStepper<'a>(&'a Table);

impl RowStepper for TableStepper<'_> {
    type Window = ();

    fn encode(&mut self, _features: &[f32]) -> Result<(), LaneError> {
        Ok(())
    }

    fn step(
        &mut self,
        _: &(),
        _row: usize,
        token: u32,
        _hist: &[i32],
    ) -> Result<Vec<f32>, LaneError> {
        let table = &self.0.0;
        table
            .get(token as usize)
            .cloned()
            .ok_or_else(|| LaneError::Device(format!("no table row for {token}")))
    }
}

/// One window of the lane runs: which model's table, its prompt and search, and the reference.
struct Item {
    model: String,
    prompt: Vec<u32>,
    search: WindowSearch,
    want: WindowResult,
}

/// Every deterministic case, plus the same prompt sampled at 0.7 with three rows, each with the
/// host reference's result.
fn lane_items() -> TestResult<(Fixture, BTreeMap<String, Table>, Vec<Item>)> {
    let fixture = fixture()?;
    let mut tables = BTreeMap::new();
    let mut items = Vec::new();
    for (name, model) in &fixture.models {
        let mut source = table(&model.logits)?;
        for (index, case) in model.cases.iter().enumerate() {
            let beam = search(&fixture, case)?;
            let sample = WindowSearch {
                strategy: Strategy::Sample {
                    temperature: 0.7,
                    best_of: 3,
                    seed: 7,
                    window: u32::try_from(index)?,
                },
                num_hypotheses: 3,
                ..beam.clone()
            };
            for search in [beam, sample] {
                let want = decode_window(&mut source, &case.prompt, &search)?;
                items.push(Item {
                    model: name.clone(),
                    prompt: case.prompt.clone(),
                    search,
                    want,
                });
            }
        }
        tables.insert(name.clone(), source);
    }
    Ok((fixture, tables, items))
}

/// Runs `order` of `items` through lanes of `groups` groups (one lane per model and rule set),
/// refilling groups as they finish; returns each item's result by index.
fn run_lanes(
    tables: &BTreeMap<String, Table>,
    items: &[Item],
    order: &[usize],
    groups: usize,
) -> TestResult<BTreeMap<usize, WindowResult>> {
    let mut buckets: Vec<((String, LaneRules), Vec<usize>)> = Vec::new();
    for &i in order {
        let key = (
            items[i].model.clone(),
            LaneRules::of(&items[i].search.rules),
        );
        match buckets.iter_mut().find(|(k, _)| *k == key) {
            Some((_, list)) => list.push(i),
            None => buckets.push((key, vec![i])),
        }
    }
    let shape = LaneShape {
        groups,
        width: 8,
        positions: 448,
        layers: 1,
        d_model: 1,
        capture_heads: 0,
        frames: 0,
        decode_capture: false,
        patience: 2.0,
    };
    let mut results = BTreeMap::new();
    for ((model, rules), list) in buckets {
        let table = tables.get(&model).ok_or("no table")?;
        let device = HostLane::new(TableStepper(table), shape, rules.clone());
        let config = LaneConfig {
            steps_per_check: 3,
            rules,
        };
        let mut lane = WhisperLane::new(device, config)?;
        let mut queue = list.into_iter();
        let mut pending = queue.next();
        while pending.is_some() || !lane.is_idle() {
            while let Some(i) = pending.filter(|_| lane.free_groups() > 0) {
                let window = LaneWindow {
                    input: Arc::<[f32]>::from(Vec::new()).into(),
                    prompt: items[i].prompt.clone(),
                    search: items[i].search.clone(),
                    align: None,
                    capture: false,
                    tag: i,
                };
                lane.admit(window).map_err(|r| r.error)?;
                pending = queue.next();
            }
            for done in lane.advance(&mut OpenGate)?.finished {
                results.insert(done.tag, done.result?);
            }
        }
    }
    Ok(results)
}

proptest! {
    #![proptest_config(ProptestConfig::with_cases(8))]

    /// Refill does not change results: whatever the arrival order and the number of groups,
    /// every window decoded in a lane equals its solo decode by the host reference, at beam
    /// widths 1 to 8, with patience, length penalties, repetition penalty, timestamp rules and
    /// sampled rows, bit for bit.
    #[test]
    fn lane_results_equal_solo_decodes_in_any_order(
        groups in 1usize..=6,
        order in Just((0..LANE_ITEMS).collect::<Vec<usize>>()).prop_shuffle(),
    ) {
        let (_, tables, items) = lane_items().map_err(|e| TestCaseError::fail(e.to_string()))?;
        prop_assert_eq!(items.len(), LANE_ITEMS);
        let got = run_lanes(&tables, &items, &order, groups)
            .map_err(|e| TestCaseError::fail(e.to_string()))?;
        prop_assert_eq!(got.len(), items.len());
        for (i, item) in items.iter().enumerate() {
            prop_assert_eq!(got.get(&i), Some(&item.want), "item {} {:?}", i, item.search.strategy);
        }
    }
}

/// Two windows (beam and sampled) per deterministic case.
const LANE_ITEMS: usize = 2 * 352;
