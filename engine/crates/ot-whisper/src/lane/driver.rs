//! [`WhisperLane`]: admits windows into free groups, launches step graphs over the active span,
//! checks, and retires finished groups so their rows take the next window.
//!
//! A window that asks for alignment ([`super::AlignRequest`]) does not retire when its search
//! finishes: its group is cleared and holds the window while its K/V slot still has the
//! window's encoder output, and right after the check the device aligns every such window in
//! one pass of rows over its best hypothesis's teacher-forced sequence
//! ([`LaneDevice::align`]); the window then leaves with its matrix. No decode step is spent on
//! it, so the `replay` group-step count stays at zero.
//!
//! A window that asks to capture its decode ([`LaneWindow::capture`]) decodes with `CAPTURE` on
//! its row from the first prompt token: the step kernels write the alignment heads'
//! probabilities at every position it feeds, and at the check that finds it done the lane reads
//! them home unprocessed ([`crate::align::HeadAttention`]). A policy that decides from the
//! attention where to stop trusting the tokens (AlignAtt, [`crate::alignatt`]) reads it there.
//! A window without it runs exactly as before: the flag is the only difference.

use std::sync::Arc;
use std::time::Instant;

use super::LaneError;
use super::admit::{AlignRequest, GroupCtl, LaneRules, LaneWindow, check_capture, check_fit};
use super::align::{Plan, check_align, plan_of};
use super::check::{group_result, soonest_finish, step_bound};
use super::device::{
    AlignWindow, GroupReadback, GroupStart, GroupWrite, LaneDevice, LaneMirror, Launch,
};
use super::gate::Gate;
use super::state::{LaneShape, flag, gstate};
use crate::align::{AlignMatrix, HeadAttention};
use crate::encoder::BATCH_CLASSES;
use crate::input::WindowSource;
use crate::observe::{CheckPhase, ModelObserver, ModelOp, NoObserver, StepKind};
use crate::reference::search::{WindowResult, plan_window};

/// How a lane runs.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LaneConfig {
    /// Steps in one graph between checks (plan default 8, from the engine config).
    pub steps_per_check: usize,
    /// The rules every window of the lane shares.
    pub rules: LaneRules,
}

/// A window the lane did not take, with the reason.
#[derive(Debug)]
pub struct Rejected<T> {
    /// The window, handed back.
    pub window: LaneWindow<T>,
    /// Why.
    pub error: LaneError,
}

/// A window that left the lane.
#[derive(Debug)]
pub struct Done<T> {
    /// The caller's tag.
    pub tag: T,
    /// Its hypotheses, or why it failed alone (its neighbours are unaffected).
    pub result: Result<WindowResult, LaneError>,
    /// The best hypothesis's alignment matrix, when the window asked for one and decoded.
    pub alignment: Option<AlignMatrix>,
    /// What the row captured while it decoded, when the window asked for it and decoded.
    pub capture: Option<HeadAttention>,
}

/// What one [`WhisperLane::advance`] did.
#[derive(Debug)]
pub struct Advance<T> {
    /// Windows that finished at this check.
    pub finished: Vec<Done<T>>,
    /// Encoder segments launched.
    pub encodes: usize,
    /// Step graphs launched.
    pub launches: usize,
    /// Whether the gate refused a launch group; the next call resumes there.
    pub gated: bool,
}

impl<T> Default for Advance<T> {
    fn default() -> Self {
        Self {
            finished: Vec::new(),
            encodes: 0,
            launches: 0,
            gated: false,
        }
    }
}

struct Waiting<T> {
    group: usize,
    slot: usize,
    window: LaneWindow<T>,
    ctl: GroupCtl,
    timestamps: bool,
    step_limit: usize,
}

struct Running<T> {
    tag: T,
    slot: usize,
    prompt_len: usize,
    ctl: GroupCtl,
    align: Option<AlignRequest>,
    capture: bool,
    steps_run: usize,
    bound: usize,
    /// Steps fed by the last check, as counted ([`WhisperLane::fed_steps`]).
    fed: usize,
}

/// A decoded window waiting for its alignment pass; its group's rows are cleared.
struct Aligning<T> {
    tag: T,
    result: WindowResult,
    window: AlignWindow,
}

enum Group<T> {
    Free,
    Waiting,
    Running(Running<T>),
    Aligning(Aligning<T>),
}

struct Encoding {
    windows: usize,
    segments: usize,
    next: usize,
}

/// The decode lane over a [`LaneDevice`].
pub struct WhisperLane<D, T> {
    device: D,
    config: LaneConfig,
    shape: LaneShape,
    groups: Vec<Group<T>>,
    free_slots: Vec<usize>,
    waiting: Vec<Waiting<T>>,
    encoding: Option<Encoding>,
    mirror: LaneMirror,
    readback: GroupReadback,
    observer: Arc<dyn ModelObserver>,
}

impl<D, T> std::fmt::Debug for WhisperLane<D, T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("WhisperLane")
            .field("groups", &self.groups.len())
            .field("waiting", &self.waiting.len())
            .finish_non_exhaustive()
    }
}

impl<D: LaneDevice, T> WhisperLane<D, T> {
    /// A lane over `device`; readies one step graph per span.
    ///
    /// # Errors
    ///
    /// [`LaneError::Fit`] for zero steps per check or an empty lane, and the errors of
    /// [`LaneDevice::prepare`].
    pub fn new(mut device: D, config: LaneConfig) -> Result<Self, LaneError> {
        let shape = *device.shape();
        if config.steps_per_check == 0 || shape.groups == 0 || shape.width == 0 {
            return Err(LaneError::Fit(
                "a lane needs groups, rows and at least one step per check".into(),
            ));
        }
        device.prepare(&shape.spans(), config.steps_per_check)?;
        Ok(Self {
            groups: (0..shape.groups).map(|_| Group::Free).collect(),
            free_slots: (0..shape.groups).rev().collect(),
            waiting: Vec::new(),
            encoding: None,
            mirror: LaneMirror::new(&shape),
            readback: GroupReadback::default(),
            observer: Arc::new(NoObserver),
            device,
            config,
            shape,
        })
    }

    /// The lane, reporting each encode, decode round and alignment to `observer`.
    #[must_use]
    pub fn with_observer(mut self, observer: Arc<dyn ModelObserver>) -> Self {
        self.observer = observer;
        self
    }

    /// Where the lane reports.
    pub fn observer(&self) -> &Arc<dyn ModelObserver> {
        &self.observer
    }

    /// The device.
    pub fn device(&self) -> &D {
        &self.device
    }

    /// The state read at the last check.
    pub fn mirror(&self) -> &LaneMirror {
        &self.mirror
    }

    /// Groups that can take a window now.
    pub fn free_groups(&self) -> usize {
        self.groups
            .iter()
            .filter(|g| matches!(g, Group::Free))
            .count()
    }

    /// Whether no window is waiting or decoding.
    pub fn is_idle(&self) -> bool {
        self.free_groups() == self.groups.len()
    }

    /// Takes `window` into the lowest free group; it is encoded and started by the next
    /// [`Self::advance`], at a check boundary.
    ///
    /// # Errors
    ///
    /// The window is handed back when its search is invalid, it does not fit the lane, or no
    /// group is free.
    pub fn admit(&mut self, window: LaneWindow<T>) -> Result<(), Box<Rejected<T>>> {
        let reject = |window, error| Err(Box::new(Rejected { window, error }));
        let plan = match plan_window(&window.prompt, &window.search) {
            Ok(plan) => plan,
            Err(e) => return reject(window, e.into()),
        };
        if let Err(e) = check_fit(&plan, window.prompt.len(), &self.shape, &self.config.rules) {
            return reject(window, e);
        }
        if let Some(e) = window
            .align
            .as_ref()
            .and_then(|a| check_align(a, &self.shape))
        {
            return reject(window, e);
        }
        if window.capture
            && let Err(e) = check_capture(&plan, window.align.is_some(), &self.shape)
        {
            return reject(window, e);
        }
        let Some(group) = self.groups.iter().position(|g| matches!(g, Group::Free)) else {
            return reject(window, LaneError::Fit("no free group".into()));
        };
        let Some(slot) = self.free_slots.pop() else {
            return reject(window, LaneError::Fit("no free K/V slot".into()));
        };
        self.groups[group] = Group::Waiting;
        self.waiting.push(Waiting {
            group,
            slot,
            ctl: GroupCtl::from_plan(&plan, &window.search),
            timestamps: plan.layout.timestamps,
            step_limit: plan.step_limit,
            window,
        });
        Ok(())
    }

    /// Encodes and starts admitted windows, launches step graphs until the soonest group can
    /// have finished, then checks and retires finished groups and aligns the decoded windows
    /// that asked for it. Every launch group asks `gate` first; a refusal returns with `gated`
    /// set and the next call resumes there.
    ///
    /// # Errors
    ///
    /// A device failure. The lane's state is then unknown and the lane should be dropped; a
    /// window that fails alone is reported in [`Advance::finished`] instead.
    pub fn advance(&mut self, gate: &mut impl Gate) -> Result<Advance<T>, LaneError> {
        let mut out = Advance::default();
        let admitting = Instant::now();
        let started = self.start_waiting(gate, &mut out)?;
        if out.encodes > 0 {
            self.observer
                .check_phase(CheckPhase::Encode, admitting.elapsed().as_secs_f64());
        }
        if !started {
            out.gated = true;
            return Ok(out);
        }
        // Windows a refused gate left waiting for their alignment at the last check.
        let leftover = Instant::now();
        if !self.align_waiting(gate, &mut out)? {
            out.gated = true;
            return Ok(out);
        }
        if !out.finished.is_empty() {
            self.observer
                .check_phase(CheckPhase::ReadState, leftover.elapsed().as_secs_f64());
        }
        let w = self.shape.width;
        let mut last = None;
        let mut soonest = usize::MAX;
        for (g, group) in self.groups.iter().enumerate() {
            let Group::Running(run) = group else {
                continue;
            };
            let fed = run.prompt_len;
            last = Some(g);
            soonest = soonest.min(soonest_finish(self.mirror.pos[g * w], fed));
        }
        let Some(last) = last else {
            return Ok(out);
        };
        let (span, steps) = (self.shape.span_of(last), self.config.steps_per_check);
        let launch = Launch::Step { span, steps };
        let started = Instant::now();
        for _ in 0..soonest.div_ceil(steps).max(1) {
            if !gate.may_launch(launch, self.device.estimate_ms(launch)) {
                out.gated = true;
                break;
            }
            self.device.launch(span, steps)?;
            out.launches += 1;
        }
        if out.launches > 0 {
            self.device.wait()?;
            let reading = Instant::now();
            self.observer
                .check_phase(CheckPhase::WaitGraph, (reading - started).as_secs_f64());
            self.device.read_state(&mut self.mirror)?;
            let active = self
                .groups
                .iter()
                .filter(|g| matches!(g, Group::Running(_)))
                .count();
            let seconds = started.elapsed().as_secs_f64();
            self.observer.exec(ModelOp::Decode, active, seconds);
            self.retire(out.launches * steps, &mut out)?;
            let aligned = self.align_waiting(gate, &mut out)?;
            self.observer
                .check_phase(CheckPhase::ReadState, reading.elapsed().as_secs_f64());
            out.gated |= !aligned;
        }
        Ok(out)
    }

    /// Aligns every decoded window waiting for it in one [`LaneDevice::align`], asking `gate`
    /// first, and retires them. Returns `false` when the gate refused; they wait for the next
    /// call.
    fn align_waiting(
        &mut self,
        gate: &mut impl Gate,
        out: &mut Advance<T>,
    ) -> Result<bool, LaneError> {
        let tokens: usize = self
            .groups
            .iter()
            .filter_map(|g| match g {
                Group::Aligning(a) => Some(a.window.sequence.len()),
                _ => None,
            })
            .sum();
        let windows = self
            .groups
            .iter()
            .filter(|g| matches!(g, Group::Aligning(_)))
            .count();
        if windows == 0 {
            return Ok(true);
        }
        let launch = Launch::Align { windows, tokens };
        if !gate.may_launch(launch, self.device.estimate_ms(launch)) {
            return Ok(false);
        }
        let mut waiting = Vec::with_capacity(windows);
        for group in &mut self.groups {
            if matches!(group, Group::Aligning(_))
                && let Group::Aligning(a) = std::mem::replace(group, Group::Free)
            {
                waiting.push(a);
            }
        }
        let started = Instant::now();
        let passes: Vec<AlignWindow> = waiting.iter().map(|a| a.window.clone()).collect();
        let matrices = self.device.align(&passes)?;
        self.observer
            .exec(ModelOp::Align, windows, started.elapsed().as_secs_f64());
        if matrices.len() != windows {
            return Err(LaneError::Device(format!(
                "{} matrices for {windows} windows",
                matrices.len()
            )));
        }
        for (a, matrix) in waiting.into_iter().zip(matrices) {
            let ended = Ended {
                result: Ok(a.result),
                alignment: Some(matrix),
                capture: None,
            };
            self.finish(a.window.slot, a.tag, ended, out);
        }
        Ok(true)
    }

    /// Runs the encoder segments of the waiting windows, then writes their groups. Returns
    /// `false` when the gate refused a segment.
    fn start_waiting(
        &mut self,
        gate: &mut impl Gate,
        out: &mut Advance<T>,
    ) -> Result<bool, LaneError> {
        let largest = BATCH_CLASSES[BATCH_CLASSES.len() - 1];
        while !self.waiting.is_empty() {
            let enc = match self.encoding.take() {
                Some(enc) => enc,
                None => {
                    let windows = self.waiting.len().min(largest);
                    Encoding {
                        windows,
                        segments: self.device.encode_segments(windows),
                        next: 0,
                    }
                }
            };
            let batch = &self.waiting[..enc.windows];
            let inputs: Vec<&WindowSource> = batch.iter().map(|w| &w.window.input).collect();
            let slots: Vec<usize> = batch.iter().map(|w| w.slot).collect();
            let mut enc = enc;
            let started = Instant::now();
            while enc.next < enc.segments {
                let launch = Launch::Encode {
                    windows: enc.windows,
                    segment: enc.next,
                    segments: enc.segments,
                };
                if !gate.may_launch(launch, self.device.estimate_ms(launch)) {
                    self.encoding = Some(enc);
                    return Ok(false);
                }
                self.device.encode_segment(&inputs, &slots, enc.next)?;
                enc.next += 1;
                out.encodes += 1;
            }
            let seconds = started.elapsed().as_secs_f64();
            self.observer.exec(ModelOp::Encode, enc.windows, seconds);
            let started: Vec<Waiting<T>> = self.waiting.drain(..enc.windows).collect();
            let writes: Vec<GroupWrite> = started
                .iter()
                .map(|w| {
                    GroupWrite::Start(GroupStart {
                        group: w.group,
                        slot: w.slot,
                        prompt: w.window.prompt.clone(),
                        timestamps: w.timestamps,
                        capture: w.window.capture,
                        ctl: w.ctl.to_words(),
                    })
                })
                .collect();
            self.device.write_groups(&writes)?;
            for w in started {
                self.mirror_start(w.group, w.timestamps, w.window.capture);
                let prompt_len = w.window.prompt.len();
                self.groups[w.group] = Group::Running(Running {
                    tag: w.window.tag,
                    slot: w.slot,
                    prompt_len,
                    ctl: w.ctl,
                    align: w.window.align,
                    capture: w.window.capture,
                    steps_run: 0,
                    bound: step_bound(prompt_len, w.step_limit),
                    fed: 0,
                });
            }
        }
        Ok(true)
    }

    /// What the device holds after a start, without reading it back.
    fn mirror_start(&mut self, group: usize, timestamps: bool, capture: bool) {
        let w = self.shape.width;
        for row in group * w..(group + 1) * w {
            self.mirror.flags[row] = 0;
            self.mirror.pos[row] = 0;
        }
        self.mirror.flags[group * w] = flag::ACTIVE
            | if timestamps { flag::TIMESTAMPS } else { 0 }
            | if capture { flag::CAPTURE } else { 0 };
        self.mirror.gstate[group] = [0; gstate::WORDS];
    }

    fn retire(&mut self, steps: usize, out: &mut Advance<T>) -> Result<(), LaneError> {
        let mut check = Check {
            steps,
            writes: Vec::new(),
            out,
            group_steps: [0; StepKind::ALL.len()],
        };
        for g in 0..self.groups.len() {
            match std::mem::replace(&mut self.groups[g], Group::Free) {
                Group::Running(run) => self.retire_running(g, run, &mut check)?,
                other => self.groups[g] = other,
            }
        }
        for (kind, steps) in StepKind::ALL.into_iter().zip(check.group_steps) {
            if steps > 0 {
                self.observer.group_steps(kind, steps);
            }
        }
        if !check.writes.is_empty() {
            self.device.write_groups(&check.writes)?;
        }
        Ok(())
    }

    /// A decoding group at a check: still running, retired, or waiting for its alignment.
    fn retire_running(
        &mut self,
        g: usize,
        mut run: Running<T>,
        check: &mut Check<'_, T>,
    ) -> Result<(), LaneError> {
        run.steps_run += check.steps;
        let fed = self.fed_steps(g).max(run.fed);
        // The prompt's last token is fed by the step that makes the first choice.
        let prompt = run.prompt_len.saturating_sub(1);
        check.add(StepKind::Prompt, fed.min(prompt) - run.fed.min(prompt));
        check.add(
            StepKind::Search,
            fed.saturating_sub(prompt) - run.fed.saturating_sub(prompt),
        );
        run.fed = fed;
        let done = self.mirror.gstate[g][gstate::STATUS] == gstate::DONE;
        if !done && run.steps_run < run.bound {
            self.groups[g] = Group::Running(run);
            return Ok(());
        }
        let result = if done {
            self.device.read_group(g, &mut self.readback)?;
            group_result(
                &self.readback,
                &run.ctl,
                g * self.shape.width,
                run.prompt_len,
                self.shape.positions,
            )
        } else {
            check.writes.push(GroupWrite::Clear(g));
            Err(LaneError::StepBound(run.bound))
        };
        let plan = match (&result, &run.align) {
            (Ok(r), Some(request)) => plan_of(r, request, &self.config.rules, &self.shape),
            _ => None,
        };
        match (result, plan) {
            (Ok(result), Some(Plan::Pass { sequence, item })) => {
                check.writes.push(GroupWrite::Clear(g));
                self.mirror_clear(g);
                self.groups[g] = Group::Aligning(Aligning {
                    tag: run.tag,
                    result,
                    window: AlignWindow {
                        group: g,
                        slot: run.slot,
                        sequence,
                        item,
                    },
                });
            }
            (result, plan) => {
                let alignment = match plan {
                    Some(Plan::Empty(matrix)) => Some(matrix),
                    _ => None,
                };
                let capture = match &result {
                    Ok(_) if run.capture => Some(self.read_capture(g)?),
                    _ => None,
                };
                let ended = Ended {
                    result,
                    alignment,
                    capture,
                };
                self.finish(run.slot, run.tag, ended, check.out);
            }
        }
        Ok(())
    }

    /// Steps group `g` has fed by the last check: every position through the last one any of
    /// its rows fed. A row that finished stays on the position it decided at, so it has fed one
    /// more than its `pos`; a cleared row fed nothing.
    fn fed_steps(&self, g: usize) -> usize {
        let w = self.shape.width;
        (g * w..(g + 1) * w)
            .filter(|r| self.mirror.flags[*r] & flag::ACTIVE != 0)
            .map(|r| {
                let pos = usize::try_from(self.mirror.pos[r]).unwrap_or(0);
                pos + usize::from(self.mirror.flags[r] & flag::DONE != 0)
            })
            .max()
            .unwrap_or(0)
    }

    /// What the first row of finished group `g` captured: every position it fed, which is
    /// through the position of its last decision (the device leaves `pos` there when the row is
    /// done).
    fn read_capture(&mut self, g: usize) -> Result<HeadAttention, LaneError> {
        let fed = usize::try_from(self.mirror.pos[g * self.shape.width]).unwrap_or(0) + 1;
        let mut out = HeadAttention::default();
        let started = Instant::now();
        self.device.read_capture(g, fed, &mut out)?;
        self.observer
            .exec(ModelOp::Align, 1, started.elapsed().as_secs_f64());
        Ok(out)
    }

    /// Frees a window's group and slot and reports it.
    fn finish(&mut self, slot: usize, tag: T, ended: Ended, out: &mut Advance<T>) {
        self.free_slots.push(slot);
        out.finished.push(Done {
            tag,
            result: ended.result,
            alignment: ended.alignment,
            capture: ended.capture,
        });
    }

    /// What the device holds after a clear, without reading it back.
    fn mirror_clear(&mut self, group: usize) {
        let w = self.shape.width;
        self.mirror.flags[group * w..(group + 1) * w].fill(0);
        self.mirror.gstate[group] = [0; gstate::WORDS];
    }
}

/// How a window left its group.
struct Ended {
    result: Result<WindowResult, LaneError>,
    alignment: Option<AlignMatrix>,
    capture: Option<HeadAttention>,
}

/// One check's retirement: the steps run since the last, the writes it queues, and what left.
struct Check<'a, T> {
    steps: usize,
    writes: Vec<GroupWrite>,
    out: &'a mut Advance<T>,
    /// Group-steps fed since the last check, by [`StepKind`] in [`StepKind::ALL`]'s order.
    group_steps: [u64; StepKind::ALL.len()],
}

impl<T> Check<'_, T> {
    fn add(&mut self, kind: StepKind, steps: usize) {
        self.group_steps[kind as usize] += u64::try_from(steps).unwrap_or(u64::MAX);
    }
}
