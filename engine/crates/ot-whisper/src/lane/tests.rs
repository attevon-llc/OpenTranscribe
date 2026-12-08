//! Lane logic on a tiny model whose every window decodes token 1 until its step limit, so each
//! window's length is exactly what its `max_new_tokens` asks for.

use std::sync::Arc;

use super::host::{HostLane, RowStepper};
use super::state::{LaneShape, flag, gstate};
use super::*;
use crate::align::AlignMatrix;
use crate::input::WindowSource;
use crate::reference::align::AlignItem;
use crate::reference::search::{Arithmetic, LogitRules, Strategy, WindowSearch};
use crate::vocab::SpecialTokens;

/// eot 2, sot 3, nospeech 4, notimestamps 5, timestamps 6 and 7.
const VOCAB: u32 = 8;
const PROMPT: [u32; 2] = [3, 5];

struct Tiny;

impl RowStepper for Tiny {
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
        let mut logits = vec![-10.0; VOCAB as usize];
        // Mostly token 1; after a 1, token 0 is a close second so beams differ.
        logits[1] = 0.0;
        logits[0] = if token == 1 { -0.5 } else { -3.0 };
        Ok(logits)
    }
}

fn logit_rules() -> LogitRules {
    LogitRules {
        special: SpecialTokens::new(2, 3, 4, 5, VOCAB).unwrap_or_else(|e| panic!("{e}")),
        suppress: Vec::new(),
        suppress_begin: Vec::new(),
        repetition_penalty: 1.0,
        no_repeat_ngram_size: 0,
        timestamps: None,
        arithmetic: Arithmetic::F32,
    }
}

/// A window of exactly `steps` decisions (the step limit of a 2-token prompt).
fn window(steps: u32, width: usize, tag: u32) -> LaneWindow<u32> {
    LaneWindow {
        input: Arc::<[f32]>::from(Vec::new()).into(),
        prompt: PROMPT.to_vec(),
        search: WindowSearch {
            rules: logit_rules(),
            strategy: Strategy::Beam {
                width,
                patience: 1.0,
            },
            length_penalty: 1.0,
            max_new_tokens: Some(2 * steps - 2),
            max_initial_timestamp_index: 50,
            num_hypotheses: 1,
            detect_language: false,
        },
        align: None,
        capture: false,
        tag,
    }
}

fn shape(groups: usize, width: usize) -> LaneShape {
    LaneShape {
        groups,
        width,
        positions: 64,
        layers: 1,
        d_model: 1,
        capture_heads: 0,
        frames: 0,
        replay_rows: 0,
        patience: 1.0,
    }
}

type Lane<D> = WhisperLane<D, u32>;

fn lane(groups: usize, width: usize, steps: usize) -> Lane<HostLane<Tiny>> {
    let rules = LaneRules::of(&logit_rules());
    let device = HostLane::new(Tiny, shape(groups, width), rules.clone());
    let config = LaneConfig {
        steps_per_check: steps,
        rules,
    };
    WhisperLane::new(device, config).unwrap_or_else(|e| panic!("{e}"))
}

fn admit<D: LaneDevice>(lane: &mut Lane<D>, w: LaneWindow<u32>) {
    if let Err(r) = lane.admit(w) {
        panic!("{}", r.error);
    }
}

/// Advances until idle; returns `(tag, generated length)` in finishing order.
fn drain<D: LaneDevice>(lane: &mut Lane<D>, gate: &mut impl Gate) -> Vec<(u32, usize)> {
    let mut done = Vec::new();
    for _ in 0..10_000 {
        if lane.is_idle() {
            return done;
        }
        let adv = lane.advance(gate).unwrap_or_else(|e| panic!("{e}"));
        for d in adv.finished {
            let len = d
                .result
                .map_or(usize::MAX, |r| r.hypotheses[0].tokens.len());
            done.push((d.tag, len));
        }
    }
    panic!("the lane did not drain");
}

fn step_spans(lane: &Lane<HostLane<Tiny>>) -> Vec<usize> {
    lane.device()
        .launches()
        .iter()
        .filter_map(|l| match l {
            Launch::Step { span, .. } => Some(*span),
            Launch::Encode { .. } => None,
        })
        .collect()
}

#[test]
fn the_span_follows_the_last_active_group_and_a_retired_slot_is_reused() {
    let mut lane = lane(4, 1, 1);
    for (tag, steps) in [(0, 12), (1, 2), (2, 2), (3, 5)] {
        admit(&mut lane, window(steps, 1, tag));
    }
    let mut gate = OpenGate;
    let mut finished = Vec::new();
    while finished.len() < 3 {
        finished.extend(
            lane.advance(&mut gate)
                .unwrap_or_else(|e| panic!("{e}"))
                .finished,
        );
    }
    // Groups 1-3 retired; group 0 alone now runs in a span of one.
    let before = step_spans(&lane).len();
    let _ = lane.advance(&mut gate);
    assert_eq!(step_spans(&lane)[before..], [1]);
    assert_eq!(lane.free_groups(), 3);
    let freed: Vec<i32> = lane.device().arrays().xslot[1..].to_vec();
    admit(&mut lane, window(3, 1, 9));
    let _ = lane.advance(&mut gate);
    // The new window took group 1, the lowest free one, and a slot a retired window freed.
    assert_eq!(*step_spans(&lane).last().unwrap_or(&0), 2);
    assert!(freed.contains(&lane.device().arrays().xslot[1]));
    let rest = drain(&mut lane, &mut gate);
    assert!(rest.contains(&(9, 3)) && rest.contains(&(0, 12)));
}

#[test]
fn refill_leaks_no_row_and_every_window_keeps_its_length() {
    for width in [1, 3] {
        let mut lane = lane(3, width, 2);
        let lengths = [7u32, 2, 4, 9, 3, 5, 2, 6];
        let mut next = 0;
        let mut done = Vec::new();
        let mut gate = OpenGate;
        while done.len() < lengths.len() {
            while next < lengths.len() && lane.free_groups() > 0 {
                admit(&mut lane, window(lengths[next], width, next as u32));
                next += 1;
            }
            for d in lane
                .advance(&mut gate)
                .unwrap_or_else(|e| panic!("{e}"))
                .finished
            {
                let r = d.result.unwrap_or_else(|e| panic!("{e}"));
                done.push((d.tag, r.hypotheses[0].tokens.len()));
            }
        }
        for (tag, len) in done {
            assert_eq!(
                len, lengths[tag as usize] as usize,
                "width {width} window {tag}"
            );
        }
        assert!(lane.is_idle());
        let a = lane.device().arrays();
        let live = (0..a.flags.len())
            .filter(|r| a.flags[*r] & flag::ACTIVE != 0 && a.flags[*r] & flag::DONE == 0)
            .count();
        assert_eq!(live, 0, "a row is still stepping after its window retired");
        // Every group and slot is free again.
        for tag in 0..3 {
            admit(&mut lane, window(2, width, tag));
        }
    }
}

#[test]
fn a_closed_gate_launches_nothing_and_an_opened_one_resumes_where_it_stopped() {
    let lengths = [5u32, 9, 3, 6];
    let run = |gate: &mut dyn FnMut(Launch, f64) -> bool| {
        let mut lane = lane(2, 2, 2);
        let mut queries = 0usize;
        let mut wrapped = |l: Launch, ms: f64| {
            queries += 1;
            gate(l, ms)
        };
        let mut next = 0;
        let mut done = Vec::new();
        for _ in 0..1000 {
            while next < lengths.len() && lane.free_groups() > 0 {
                admit(&mut lane, window(lengths[next], 2, next as u32));
                next += 1;
            }
            for d in lane
                .advance(&mut wrapped)
                .unwrap_or_else(|e| panic!("{e}"))
                .finished
            {
                done.push((d.tag, d.result.map(|r| r.hypotheses).ok()));
            }
            if next == lengths.len() && lane.is_idle() {
                break;
            }
        }
        done.sort_by_key(|d| d.0);
        (done, queries, lane.device().launches().len())
    };

    let mut closed = lane(2, 2, 2);
    admit(&mut closed, window(4, 2, 0));
    let adv = closed
        .advance(&mut |_: Launch, _: f64| false)
        .unwrap_or_else(|e| panic!("{e}"));
    assert!(adv.gated && adv.encodes == 0 && adv.launches == 0);
    assert!(closed.device().launches().is_empty());

    let (open, open_queries, open_launches) = run(&mut |_, _| true);
    assert_eq!(
        open_queries, open_launches,
        "one gate query per launch group"
    );
    let mut tick = 0u32;
    let (flaky, _, _) = run(&mut |_, _| {
        tick += 1;
        !tick.is_multiple_of(3)
    });
    assert_eq!(open.len(), lengths.len());
    assert_eq!(open, flaky);
}

/// A device that never reports one group finished.
struct Stuck(HostLane<Tiny>, usize);

impl LaneDevice for Stuck {
    fn shape(&self) -> &LaneShape {
        self.0.shape()
    }
    fn prepare(&mut self, spans: &[usize], steps: usize) -> Result<(), LaneError> {
        self.0.prepare(spans, steps)
    }
    fn encode_segments(&self, windows: usize) -> usize {
        self.0.encode_segments(windows)
    }
    fn encode_segment(
        &mut self,
        f: &[&WindowSource],
        s: &[usize],
        seg: usize,
    ) -> Result<(), LaneError> {
        self.0.encode_segment(f, s, seg)
    }
    fn write_groups(&mut self, writes: &[GroupWrite]) -> Result<(), LaneError> {
        self.0.write_groups(writes)
    }
    fn launch(&mut self, span: usize, steps: usize) -> Result<(), LaneError> {
        self.0.launch(span, steps)
    }
    fn read_state(&mut self, mirror: &mut LaneMirror) -> Result<(), LaneError> {
        self.0.read_state(mirror)?;
        mirror.gstate[self.1][gstate::STATUS] = gstate::RUNNING;
        Ok(())
    }
    fn read_group(&mut self, group: usize, out: &mut GroupReadback) -> Result<(), LaneError> {
        self.0.read_group(group, out)
    }
    fn read_alignment(
        &mut self,
        group: usize,
        item: AlignItem,
        out: &mut AlignMatrix,
    ) -> Result<(), LaneError> {
        self.0.read_alignment(group, item, out)
    }
    fn read_capture(
        &mut self,
        group: usize,
        positions: usize,
        out: &mut crate::align::HeadAttention,
    ) -> Result<(), LaneError> {
        self.0.read_capture(group, positions, out)
    }
    fn estimate_ms(&self, launch: Launch) -> f64 {
        self.0.estimate_ms(launch)
    }
}

#[test]
fn a_window_past_its_step_bound_fails_alone() {
    let rules = LaneRules::of(&logit_rules());
    let device = Stuck(HostLane::new(Tiny, shape(3, 1), rules.clone()), 1);
    let config = LaneConfig {
        steps_per_check: 4,
        rules,
    };
    let mut lane = WhisperLane::new(device, config).unwrap_or_else(|e| panic!("{e}"));
    for (tag, steps) in [(0, 6), (1, 3), (2, 10)] {
        admit(&mut lane, window(steps, 1, tag));
    }
    let mut results = Vec::new();
    for _ in 0..100 {
        if lane.is_idle() {
            break;
        }
        results.extend(
            lane.advance(&mut OpenGate)
                .unwrap_or_else(|e| panic!("{e}"))
                .finished,
        );
    }
    results.sort_by_key(|d| d.tag);
    assert!(matches!(results[1].result, Err(LaneError::StepBound(4))));
    for (d, len) in [(&results[0], 6), (&results[2], 10)] {
        let tokens = d.result.as_ref().map(|r| r.hypotheses[0].tokens.len());
        assert_eq!(tokens.ok(), Some(len), "window {}", d.tag);
    }
    // The failed group was cleared, so it no longer steps.
    assert!(lane.device().0.arrays().flags[1] == 0);
}

#[test]
fn windows_that_do_not_fit_are_handed_back() {
    let mut lane = lane(1, 2, 1);
    let mut other = window(3, 1, 0);
    other.search.rules.suppress = vec![1];
    let wide = window(3, 3, 1);
    for w in [other, wide] {
        let tag = w.tag;
        let rejected = lane
            .admit(w)
            .err()
            .unwrap_or_else(|| panic!("{tag} admitted"));
        assert!(matches!(rejected.error, LaneError::Fit(_)), "{tag}");
        assert_eq!(rejected.window.tag, tag);
    }
    admit(&mut lane, window(3, 2, 2));
    let full = lane.admit(window(3, 1, 3)).err().map(|r| r.window.tag);
    assert_eq!(full, Some(3));
}

/// Logits that depend only on the last token, as a lane stepper and as the reference's source.
#[derive(Clone)]
struct Table(Vec<Vec<f32>>);

impl RowStepper for Table {
    type Window = ();

    fn encode(&mut self, _features: &[f32]) -> Result<(), LaneError> {
        Ok(())
    }

    fn step(&mut self, _: &(), _row: usize, token: u32, _: &[i32]) -> Result<Vec<f32>, LaneError> {
        Ok(self.0[token as usize].clone())
    }
}

impl crate::reference::search::LogitSource for Table {
    fn logits(&mut self, tokens: &[u32]) -> Vec<f32> {
        tokens
            .last()
            .map_or_else(Vec::new, |t| self.0[*t as usize].clone())
    }
}

proptest::proptest! {
    #![proptest_config(proptest::prelude::ProptestConfig::with_cases(64))]

    /// With a length penalty of 0 a window ends only when its top beam finishes, so more than
    /// `C + W - 1` hypotheses can finish; the lane's bounded store must still return what the
    /// reference's unbounded list returns.
    #[test]
    fn a_full_finished_store_keeps_what_an_unbounded_list_would(
        rows in proptest::collection::vec(
            proptest::collection::vec(-4.0f32..0.0, VOCAB as usize), VOCAB as usize),
        width in 2usize..=4,
    ) {
        // Token 1 leads every row, so the top beam rarely ends and other beams keep finishing.
        let table = Table(rows.into_iter().map(|mut r| { r[1] += 2.0; r }).collect());
        let mut w = window(30, width, 0);
        w.search.length_penalty = 0.0;
        w.search.num_hypotheses = width;
        let want = crate::reference::search::decode_window(&mut table.clone(), &w.prompt, &w.search)
            .map_err(|e| proptest::prelude::TestCaseError::fail(e.to_string()))?;
        let rules = LaneRules::of(&logit_rules());
        let device = HostLane::new(table, shape(1, width), rules.clone());
        let config = LaneConfig { steps_per_check: 4, rules };
        let mut lane: Lane<HostLane<Table>> =
            WhisperLane::new(device, config).map_err(|e| proptest::prelude::TestCaseError::fail(e.to_string()))?;
        admit(&mut lane, w);
        let mut got = None;
        for _ in 0..100 {
            let adv = lane.advance(&mut OpenGate)
                .map_err(|e| proptest::prelude::TestCaseError::fail(e.to_string()))?;
            if let Some(done) = adv.finished.into_iter().next() {
                got = done.result.ok();
                break;
            }
        }
        proptest::prop_assert_eq!(got, Some(want));
    }
}

/// Three poor hypotheses finish first (steps 0-2, scores near -6, -7 and -8) and fill the
/// `C + W - 1 = 3` slots of a beam-2 group; better ones (near -1.3 and lower) finish after them
/// at every step. With a length penalty of 0 the top beam never ends, so the store overflows and
/// the best two must displace the early ones, as in the reference's unbounded list.
#[test]
fn better_late_hypotheses_displace_early_ones_from_a_full_store() {
    let mut rows = vec![vec![-30.0f32; VOCAB as usize]; VOCAB as usize];
    for (last, next, eot) in [
        (5usize, 0usize, -6.0f32),
        (0, 1, -7.0),
        (1, 6, -8.0),
        (6, 6, -1.0),
    ] {
        rows[last][next] = 0.0;
        rows[last][2] = eot;
    }
    let table = Table(rows);
    let mut w = window(20, 2, 0);
    w.search.length_penalty = 0.0;
    w.search.num_hypotheses = 2;
    let want = crate::reference::search::decode_window(&mut table.clone(), &w.prompt, &w.search)
        .unwrap_or_else(|e| panic!("{e}"));
    assert!(want.hypotheses.iter().all(|h| h.score > -5.0), "{want:?}");
    let rules = LaneRules::of(&logit_rules());
    let device = HostLane::new(table, shape(1, 2), rules.clone());
    let config = LaneConfig {
        steps_per_check: 4,
        rules,
    };
    let mut lane: Lane<HostLane<Table>> =
        WhisperLane::new(device, config).unwrap_or_else(|e| panic!("{e}"));
    admit(&mut lane, w);
    let mut got = None;
    for _ in 0..100 {
        let adv = lane
            .advance(&mut OpenGate)
            .unwrap_or_else(|e| panic!("{e}"));
        if let Some(done) = adv.finished.into_iter().next() {
            got = done.result.ok();
            break;
        }
    }
    assert!(
        lane.device().arrays().gstate[0][gstate::FINISHED] > 3,
        "the store never overflowed"
    );
    assert_eq!(got, Some(want));
}
