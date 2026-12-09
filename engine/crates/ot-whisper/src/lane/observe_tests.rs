//! What a lane reports at its checks, on a tiny model that captures one alignment head, so a
//! window replays its best hypothesis after its search: the group-steps by kind
//! (`ModelObserver::group_steps`) and the phases of the device thread's time
//! (`ModelObserver::check_phase`).

use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use super::host::{HostLane, RowStepper};
use super::*;
use crate::align::{AlignMatrix, HeadAttention};
use crate::input::WindowSource;
use crate::observe::{CheckPhase, Direction, Memory, ModelObserver, StepKind, TransferKind};
use crate::reference::align::AlignItem;
use crate::reference::align::AlignPost;
use crate::reference::search::{Arithmetic, LogitRules, Strategy, WindowSearch};
use crate::vocab::SpecialTokens;

/// eot 2, sot 3, nospeech 4, notimestamps 5, timestamps 6 and 7.
const VOCAB: u32 = 8;
/// Encoder frames of the tiny model.
const FRAMES: usize = 4;

/// Chooses token 1 at every step until the step limit; captures a flat attention.
struct Flat;

impl RowStepper for Flat {
    type Window = ();

    fn encode(&mut self, _features: &[f32]) -> Result<(), LaneError> {
        Ok(())
    }

    fn step(&mut self, _: &(), _: usize, _: u32, _: &[i32]) -> Result<Vec<f32>, LaneError> {
        let mut logits = vec![-10.0; VOCAB as usize];
        logits[1] = 0.0;
        Ok(logits)
    }

    fn step_capture(
        &mut self,
        window: &(),
        row: usize,
        token: u32,
        hist: &[i32],
    ) -> Result<(Vec<f32>, Vec<Vec<f32>>), LaneError> {
        let logits = self.step(window, row, token, hist)?;
        Ok((logits, vec![vec![0.25; FRAMES]]))
    }
}

/// Group-steps reported, by kind, and seconds reported, by phase.
#[derive(Debug, Default)]
struct Steps(Mutex<[u64; 3]>, Mutex<[f64; 5]>);

impl ModelObserver for Steps {
    fn transfer(&self, _: Direction, _: TransferKind, _: u64, _: Memory) {}

    fn group_steps(&self, kind: StepKind, steps: u64) {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)[kind as usize] += steps;
    }

    fn check_phase(&self, phase: CheckPhase, seconds: f64) {
        self.1.lock().unwrap_or_else(PoisonError::into_inner)[phase as usize] += seconds;
    }
}

fn rules() -> LogitRules {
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

fn aligning_shape() -> LaneShape {
    LaneShape {
        groups: 2,
        width: 2,
        positions: 64,
        layers: 1,
        d_model: 1,
        capture_heads: 0,
        frames: FRAMES,
        replay_rows: 0,
        patience: 1.0,
    }
    .aligning(1)
}

fn flat_lane() -> HostLane<Flat> {
    HostLane::new(Flat, aligning_shape(), LaneRules::of(&rules()))
        .with_alignment_heads(vec![[0, 0]], AlignPost::default())
}

fn aligned_window(prompt: Vec<u32>, decisions: u32, tag: u32) -> LaneWindow<u32> {
    LaneWindow {
        input: Arc::<[f32]>::from(Vec::new()).into(),
        prompt,
        search: WindowSearch {
            rules: rules(),
            strategy: Strategy::Beam {
                width: 2,
                patience: 1.0,
            },
            length_penalty: 1.0,
            max_new_tokens: Some(2 * decisions - 2),
            max_initial_timestamp_index: 50,
            num_hypotheses: 1,
            detect_language: false,
        },
        align: Some(AlignRequest {
            start_sequence: vec![3],
            num_frames: 2 * FRAMES,
        }),
        capture: false,
        tag,
    }
}

/// The host lane, slowed down where a device spends its time: the encoder, the step graphs and
/// the read backs.
struct Slow(HostLane<Flat>);

const NAP: Duration = Duration::from_millis(4);

impl LaneDevice for Slow {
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
        std::thread::sleep(NAP);
        self.0.encode_segment(f, s, seg)
    }
    fn write_groups(&mut self, writes: &[GroupWrite]) -> Result<(), LaneError> {
        self.0.write_groups(writes)
    }
    fn launch(&mut self, span: usize, steps: usize) -> Result<(), LaneError> {
        self.0.launch(span, steps)
    }
    fn wait(&mut self) -> Result<(), LaneError> {
        std::thread::sleep(NAP);
        self.0.wait()
    }
    fn read_state(&mut self, mirror: &mut LaneMirror) -> Result<(), LaneError> {
        std::thread::sleep(NAP);
        self.0.read_state(mirror)
    }
    fn read_group(&mut self, group: usize, out: &mut GroupReadback) -> Result<(), LaneError> {
        std::thread::sleep(NAP);
        self.0.read_group(group, out)
    }
    fn read_alignment(
        &mut self,
        group: usize,
        item: AlignItem,
        out: &mut AlignMatrix,
    ) -> Result<(), LaneError> {
        std::thread::sleep(NAP);
        self.0.read_alignment(group, item, out)
    }
    fn read_capture(
        &mut self,
        group: usize,
        positions: usize,
        out: &mut HeadAttention,
    ) -> Result<(), LaneError> {
        self.0.read_capture(group, positions, out)
    }
    fn estimate_ms(&self, launch: Launch) -> f64 {
        self.0.estimate_ms(launch)
    }
}

#[test]
fn the_check_phases_cover_the_wall_time_of_every_advance() {
    let config = LaneConfig {
        steps_per_check: 3,
        rules: LaneRules::of(&rules()),
    };
    let steps = Arc::new(Steps::default());
    let mut lane = WhisperLane::new(Slow(flat_lane()), config)
        .unwrap_or_else(|e| panic!("{e}"))
        .with_observer(Arc::clone(&steps) as Arc<dyn ModelObserver>);
    for tag in 0..2 {
        if let Err(r) = lane.admit(aligned_window(vec![3, 5], 4 + tag, tag)) {
            panic!("{}", r.error);
        }
    }
    let mut wall = 0.0;
    for _ in 0..100 {
        if lane.is_idle() {
            break;
        }
        let started = Instant::now();
        let adv = lane
            .advance(&mut OpenGate)
            .unwrap_or_else(|e| panic!("{e}"));
        wall += started.elapsed().as_secs_f64();
        assert!(adv.finished.iter().all(|d| d.result.is_ok()));
    }
    assert!(lane.is_idle());
    let phases = *steps.1.lock().unwrap_or_else(PoisonError::into_inner);
    let sum: f64 = phases.iter().sum();
    assert!(
        (sum - wall).abs() <= 0.05 * wall,
        "phases {phases:?} sum to {sum} s of {wall} s"
    );
    for phase in [
        CheckPhase::Encode,
        CheckPhase::WaitGraph,
        CheckPhase::ReadState,
    ] {
        assert!(phases[phase as usize] > 0.0, "no {phase:?}");
    }
    assert_eq!(
        phases[CheckPhase::Admit as usize],
        0.0,
        "host admission is the executor's phase; the lane reports its encoder as encode"
    );
}

#[test]
fn every_check_counts_the_prompt_search_and_replay_steps_a_window_took() {
    let config = LaneConfig {
        steps_per_check: 3,
        rules: LaneRules::of(&rules()),
    };
    let steps = Arc::new(Steps::default());
    let mut lane = WhisperLane::new(flat_lane(), config)
        .unwrap_or_else(|e| panic!("{e}"))
        .with_observer(Arc::clone(&steps) as Arc<dyn ModelObserver>);
    // A prompt of four tokens: three are fed before the step that makes the first choice.
    let prompt = vec![3, 5, 1, 1];
    let decisions = 7;
    let window = aligned_window(prompt.clone(), decisions, 0);
    if let Err(r) = lane.admit(window) {
        panic!("{}", r.error);
    }
    let mut done = None;
    for _ in 0..100 {
        let adv = lane
            .advance(&mut OpenGate)
            .unwrap_or_else(|e| panic!("{e}"));
        if let Some(d) = adv.finished.into_iter().next() {
            done = Some(d);
            break;
        }
    }
    let done = done.unwrap_or_else(|| panic!("the window did not finish"));
    let result = done.result.unwrap_or_else(|e| panic!("{e}"));
    assert!(
        done.alignment.is_some_and(|m| m.frames > 0),
        "no replay ran"
    );
    // The model never chooses `<|endoftext|>`: each decision added one token until the limit.
    let chosen = result.hypotheses[0].tokens.len();
    let text = result.hypotheses[0]
        .tokens
        .iter()
        .filter(|t| **t < 2)
        .count();
    assert!(text > 0);
    // The replay feeds start sequence, <|notimestamps|>, the text and <|endoftext|>.
    let replay = 1 + 1 + text + 1;
    let got = *steps.0.lock().unwrap_or_else(PoisonError::into_inner);
    assert_eq!(
        got,
        [(prompt.len() - 1) as u64, chosen as u64, replay as u64],
        "[prompt, search, replay] group-steps"
    );
}
