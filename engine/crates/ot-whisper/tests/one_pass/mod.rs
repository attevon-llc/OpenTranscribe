//! The one-pass alignment (GPU speed plan W1) against the stepwise replay it replaced, on turbo.
//! Declared by `tests/batch_invariance_gpu.rs`, which holds the model loader, the recording, the
//! lane probe and the report these probes use; run as it is (`--test batch_invariance_gpu`).
//!
//! A lane aligns a decoded window as passes of rows over its decoder scratch
//! (`ot_whisper::cuda::pass`). A lane of one group of one row has one row of scratch, so it runs
//! every pass one position per decode, each row attending to the keys the rows before it wrote:
//! that is the stepwise replay on the device, the decoder step the lane used to spend per
//! position. Lanes of 8 and 32 groups run the same sequences as chunks of 8 and 32 rows, several
//! windows to a pass. The bar is the stepwise replay's bits, so every comparison is on raw bits.
//!
//! - `the_one_pass_alignment_is_the_stepwise_replay_at_1_8_and_32_groups`: greedy lanes of 1, 8
//!   and 32 groups give every window the one-row lane's tokens, matrix and token probabilities;
//!   beam-5 lanes of 1, 8 and 32 groups give each window the same as each other. No lane spends a
//!   group-step replaying: `ModelObserver::group_steps` never reports `StepKind::Replay`, the
//!   `replay` series of `ot_engine_whisper_lane_group_steps_total`.

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, PoisonError};

use ot_whisper::input::WindowSource;
use ot_whisper::lane::AlignRequest;
use ot_whisper::observe::{Direction, Memory, ModelObserver, StepKind, TransferKind};

use super::{
    Decoded, Probe, ProbeResult, Recording, Report, card, describe, model, one_at_a_time, turbo,
};

/// Group counts of the lanes compared; the first runs the stepwise replay when its width is 1.
const GROUPS: [usize; 3] = [1, 8, 32];

/// Windows of the recording decoded.
const WINDOWS: usize = 8;

/// Search and replay group-steps a lane reported.
#[derive(Debug, Default)]
struct GroupSteps(Mutex<[u64; 2]>);

impl GroupSteps {
    fn get(&self) -> [u64; 2] {
        *self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl ModelObserver for GroupSteps {
    fn transfer(&self, _: Direction, _: TransferKind, _: u64, _: Memory) {}

    fn group_steps(&self, kind: StepKind, steps: u64) {
        let at = match kind {
            StepKind::Prompt => return,
            StepKind::Search => 0,
            StepKind::Replay => 1,
        };
        self.0.lock().unwrap_or_else(PoisonError::into_inner)[at] += steps;
    }
}

fn bits(values: &[f32]) -> Vec<u32> {
    values.iter().map(|v| v.to_bits()).collect()
}

/// Window `i` of `got` against `want`: tokens, then the alignment's bits.
fn compare(report: &mut Report, label: &str, i: usize, (got, want): (&Decoded, &Decoded)) {
    report.equal(
        || format!("{label}: window {i}: {}", describe(got, want)),
        &got.0.hypotheses[0].tokens,
        &want.0.hypotheses[0].tokens,
    );
    let (Some(g), Some(w)) = (&got.1, &want.1) else {
        report.equal(
            || format!("{label}: window {i}: an alignment is missing"),
            &got.1.is_some(),
            &true,
        );
        return;
    };
    report.equal(
        || format!("{label}: window {i}: matrix shape"),
        &(g.rows, g.frames),
        &(w.rows, w.frames),
    );
    report.equal(
        || format!("{label}: window {i}: {}", describe(got, want)),
        &(bits(&g.values), bits(&g.text_token_probs)),
        &(bits(&w.values), bits(&w.text_token_probs)),
    );
}

#[test]
fn the_one_pass_alignment_is_the_stepwise_replay_at_1_8_and_32_groups() -> ProbeResult {
    let _card = one_at_a_time();
    let Some(runtime) = card()? else {
        return Ok(());
    };
    let weights = turbo()?;
    let model = model(&runtime, &weights, None)?;
    let recording = Recording::load(WINDOWS, weights.manifest().tokens.no_timestamps)?;
    let n_mels = model.dims().num_mel_bins;
    let inputs: Vec<(WindowSource, Option<AlignRequest>)> = (0..WINDOWS)
        .map(|i| {
            Ok((
                recording.features(i, n_mels)?.into(),
                Some(recording.align(i)),
            ))
        })
        .collect::<ProbeResult<_>>()?;
    let order: Vec<usize> = (0..WINDOWS).collect();
    let mut report = Report::new("one-pass alignment");
    for width in [1u32, 5] {
        let mut runs: Vec<(usize, BTreeMap<usize, Decoded>)> = Vec::new();
        for groups in GROUPS {
            let steps = Arc::new(GroupSteps::default());
            let observer: Arc<dyn ModelObserver> = steps.clone();
            let search = recording.search(&weights, width)?;
            let shape = (groups, width as usize);
            let mut probe = Probe::new(
                &model,
                &weights,
                shape,
                (search, recording.prompt.clone()),
                true,
            )?
            .observed(observer);
            runs.push((groups, probe.decode(&inputs, &order)?));
            let [search, replay] = steps.get();
            report.equal(
                || format!("{groups} groups x {width}: {replay} replay group-steps"),
                &replay,
                &0,
            );
            report.equal(
                || format!("{groups} groups x {width}: no search group-step"),
                &(search > 0),
                &true,
            );
        }
        let Some(((_, want), rest)) = runs.split_first() else {
            continue;
        };
        let reference = if width == 1 {
            "the stepwise replay (1 group x 1)"
        } else {
            "1 group x 5"
        };
        for (groups, got) in rest {
            let label = format!("{groups} groups x {width} vs {reference}");
            for (i, w) in want {
                compare(&mut report, &label, *i, (&got[i], w));
            }
        }
    }
    report.finish()
}
