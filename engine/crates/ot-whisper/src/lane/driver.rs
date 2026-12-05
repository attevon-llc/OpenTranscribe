//! [`WhisperLane`]: admits windows into free groups, launches step graphs over the active span,
//! checks, and retires finished groups so their rows take the next window.

use super::LaneError;
use super::admit::{GroupCtl, LaneRules, LaneWindow, check_fit};
use super::check::{group_result, soonest_finish, step_bound};
use super::device::{GroupReadback, GroupStart, GroupWrite, LaneDevice, LaneMirror, Launch};
use super::gate::Gate;
use super::state::{LaneShape, flag, gstate};
use crate::encoder::BATCH_CLASSES;
use crate::reference::search::{WindowResult, plan_window};

/// How a lane runs.
#[derive(Debug, Clone, PartialEq)]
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
    steps_run: usize,
    bound: usize,
}

enum Group<T> {
    Free,
    Waiting,
    Running(Running<T>),
}

struct Encoding {
    windows: usize,
    segments: usize,
    next: usize,
}

/// The decode lane over a [`LaneDevice`] (plan section 5.7).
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
            device,
            config,
            shape,
        })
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
    /// have finished, then checks and retires finished groups. Every launch group asks `gate`
    /// first; a refusal returns with `gated` set and the next call resumes there.
    ///
    /// # Errors
    ///
    /// A device failure. The lane's state is then unknown and the lane should be dropped; a
    /// window that fails alone is reported in [`Advance::finished`] instead.
    pub fn advance(&mut self, gate: &mut impl Gate) -> Result<Advance<T>, LaneError> {
        let mut out = Advance::default();
        if !self.start_waiting(gate, &mut out)? {
            out.gated = true;
            return Ok(out);
        }
        let w = self.shape.width;
        let mut last = None;
        let mut soonest = usize::MAX;
        for (g, group) in self.groups.iter().enumerate() {
            if let Group::Running(run) = group {
                last = Some(g);
                soonest = soonest.min(soonest_finish(self.mirror.pos[g * w], run.prompt_len));
            }
        }
        let Some(last) = last else {
            return Ok(out);
        };
        let (span, steps) = (self.shape.span_of(last), self.config.steps_per_check);
        let launch = Launch::Step { span, steps };
        for _ in 0..soonest.div_ceil(steps).max(1) {
            if !gate.may_launch(launch, self.device.estimate_ms(launch)) {
                out.gated = true;
                break;
            }
            self.device.launch(span, steps)?;
            out.launches += 1;
        }
        if out.launches > 0 {
            self.device.read_state(&mut self.mirror)?;
            self.retire(out.launches * steps, &mut out)?;
        }
        Ok(out)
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
            let features: Vec<&[f32]> = batch.iter().map(|w| &*w.window.features).collect();
            let slots: Vec<usize> = batch.iter().map(|w| w.slot).collect();
            let mut enc = enc;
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
                self.device.encode_segment(&features, &slots, enc.next)?;
                enc.next += 1;
                out.encodes += 1;
            }
            let started: Vec<Waiting<T>> = self.waiting.drain(..enc.windows).collect();
            let writes: Vec<GroupWrite> = started
                .iter()
                .map(|w| {
                    GroupWrite::Start(GroupStart {
                        group: w.group,
                        slot: w.slot,
                        prompt: w.window.prompt.clone(),
                        timestamps: w.timestamps,
                        ctl: w.ctl.to_words(),
                    })
                })
                .collect();
            self.device.write_groups(&writes)?;
            for w in started {
                self.mirror_start(w.group, w.timestamps);
                let prompt_len = w.window.prompt.len();
                self.groups[w.group] = Group::Running(Running {
                    tag: w.window.tag,
                    slot: w.slot,
                    prompt_len,
                    ctl: w.ctl,
                    steps_run: 0,
                    bound: step_bound(prompt_len, w.step_limit),
                });
            }
        }
        Ok(true)
    }

    /// What the device holds after a start, without reading it back.
    fn mirror_start(&mut self, group: usize, timestamps: bool) {
        let w = self.shape.width;
        for row in group * w..(group + 1) * w {
            self.mirror.flags[row] = 0;
            self.mirror.pos[row] = 0;
        }
        self.mirror.flags[group * w] = flag::ACTIVE | if timestamps { flag::TIMESTAMPS } else { 0 };
        self.mirror.gstate[group] = [0; gstate::WORDS];
    }

    fn retire(&mut self, steps: usize, out: &mut Advance<T>) -> Result<(), LaneError> {
        let mut clears = Vec::new();
        for g in 0..self.groups.len() {
            let Group::Running(run) = &mut self.groups[g] else {
                continue;
            };
            run.steps_run += steps;
            let done = self.mirror.gstate[g][gstate::STATUS] == gstate::DONE;
            if !done && run.steps_run < run.bound {
                continue;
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
                clears.push(GroupWrite::Clear(g));
                Err(LaneError::StepBound(run.bound))
            };
            if let Group::Running(run) = std::mem::replace(&mut self.groups[g], Group::Free) {
                self.free_slots.push(run.slot);
                out.finished.push(Done {
                    tag: run.tag,
                    result,
                });
            }
        }
        if !clears.is_empty() {
            self.device.write_groups(&clears)?;
        }
        Ok(())
    }
}
