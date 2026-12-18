//! The two reports of a run: `tuning.json` (every cell, for tools) and `tuning.md` (the curves
//! as tables, the chosen values and why, for the reviewer).

use std::fmt::Write as _;

use serde::Serialize;

use super::constraints::Constraints;
use super::outcome::{Fate, Measured, Outcome, StopReason, TraceRow};
use super::proposal::Change;

/// `schema` of `tuning.json`.
pub(crate) const TUNING_SCHEMA: &str = "ot-tuning/v1";

/// What the reports describe besides the outcome.
#[derive(Debug, Clone, Serialize)]
pub(crate) struct Run<'a> {
    /// The starting profile.
    pub profile: &'a str,
    /// The proposed profile's name.
    pub name: &'a str,
    /// sha256 of the load mix file.
    pub mix_id: &'a str,
    /// `gpu.vram_budget_mb` the cells ran under.
    pub vram_budget_mb: u64,
    /// Seconds per run.
    pub seconds: u64,
    /// Runs per cell.
    pub runs: u32,
    /// What a candidate was judged against.
    pub constraints: &'a Constraints,
}

#[derive(Serialize)]
struct Json<'a> {
    schema: &'static str,
    run: &'a Run<'a>,
    stop: StopReason,
    passes: u32,
    base: &'a Measured,
    best: &'a super::outcome::Confirmed,
    finalists: &'a [super::outcome::Confirmed],
    changes: Vec<ChangeJson>,
    cells: &'a [TraceRow],
}

#[derive(Serialize)]
struct ChangeJson {
    key: String,
    was: Option<toml::Value>,
    now: toml::Value,
}

/// `tuning.json`.
///
/// # Errors
///
/// A serialisation failure, which only a non-finite number could cause.
pub(crate) fn json(
    run: &Run<'_>,
    outcome: &Outcome,
    changes: &[Change],
) -> Result<String, serde_json::Error> {
    serde_json::to_string_pretty(&Json {
        schema: TUNING_SCHEMA,
        run,
        stop: outcome.stop,
        passes: outcome.passes,
        base: &outcome.base,
        best: &outcome.best,
        finalists: &outcome.finalists,
        changes: changes
            .iter()
            .map(|c| ChangeJson {
                key: c.key(),
                was: c.was.clone(),
                now: c.value.clone(),
            })
            .collect(),
        cells: &outcome.trace,
    })
}

/// `tuning.md`.
#[must_use]
pub(crate) fn markdown(run: &Run<'_>, outcome: &Outcome, changes: &[Change]) -> String {
    let mut out = String::new();
    let best = &outcome.best.confirmed;
    let gain = (best.throughput / outcome.base.throughput - 1.0) * 100.0;
    let _ = writeln!(out, "# Tuning report: {}\n", run.name);
    let _ = writeln!(
        out,
        "Starting profile `{}`, VRAM budget {} MB, {} runs of {} s per cell, load mix `{}`.\n",
        run.profile,
        run.vram_budget_mb,
        run.runs,
        run.seconds,
        &run.mix_id[..run.mix_id.len().min(12)]
    );
    let _ = writeln!(
        out,
        "Throughput {:.1} audio-s/s against {:.1} at the start ({gain:+.1}%), confirmed at {} s. \
         The search stopped after {} pass(es): {}.\n",
        best.throughput,
        outcome.base.throughput,
        run.seconds * 2,
        outcome.passes,
        stop_text(outcome.stop),
    );
    constraints_section(&mut out, run);
    changes_section(&mut out, changes);
    finalists_section(&mut out, outcome);
    curves_section(&mut out, &outcome.trace);
    out
}

fn stop_text(stop: StopReason) -> &'static str {
    match stop {
        StopReason::Converged => "a whole pass changed nothing",
        StopReason::Budget => "the time budget ran out before the descent converged",
        StopReason::PassLimit => "the pass limit was reached before the descent converged",
    }
}

fn constraints_section(out: &mut String, run: &Run<'_>) {
    let _ = writeln!(out, "## Constraints\n");
    for (key, bound) in &run.constraints.live_p95_ms {
        let _ = writeln!(out, "- `{key}` p95 at most {bound} ms");
    }
    let _ = writeln!(
        out,
        "- VRAM peak at most {:.0}% of the budget\n- no out-of-memory event and no RESOURCE_EXHAUSTED\n",
        (1.0 - run.constraints.min_headroom) * 100.0
    );
}

fn changes_section(out: &mut String, changes: &[Change]) {
    let _ = writeln!(out, "## Chosen values\n");
    if changes.is_empty() {
        let _ = writeln!(
            out,
            "No value changed: the starting profile is the best found.\n"
        );
        return;
    }
    let _ = writeln!(out, "| Key | Was | Now |\n|---|---|---|");
    for c in changes {
        let was = c
            .was
            .as_ref()
            .map_or_else(|| "(default)".to_owned(), ToString::to_string);
        let _ = writeln!(out, "| `{}` | {was} | {} |", c.key(), c.value);
    }
    out.push('\n');
}

fn finalists_section(out: &mut String, outcome: &Outcome) {
    let _ = writeln!(out, "## Finalists, confirmed at double length\n");
    let _ = writeln!(
        out,
        "| Config | Search | Confirmed | Spread | VRAM peak MB | Verdict |\n|---|---|---|---|---|---|"
    );
    for f in &outcome.finalists {
        let c = &f.confirmed;
        let _ = writeln!(
            out,
            "| `{}` | {:.1} | {:.1} | {:.1} | {} | {} |",
            &f.config_sha256[..12],
            f.search_throughput,
            c.throughput,
            c.spread,
            c.vram_peak_mb,
            verdict(c),
        );
    }
    out.push('\n');
}

fn verdict(m: &Measured) -> String {
    if m.feasible() {
        "feasible".to_owned()
    } else {
        m.violations
            .iter()
            .map(ToString::to_string)
            .collect::<Vec<_>>()
            .join("; ")
    }
}

/// One table per (pass, knob): the curve of that knob against the incumbent of the time.
fn curves_section(out: &mut String, trace: &[TraceRow]) {
    let _ = writeln!(out, "## Search curves\n");
    let mut current: Option<(u32, &str)> = None;
    for row in trace {
        if current != Some((row.pass, row.knob.as_str())) {
            current = Some((row.pass, row.knob.as_str()));
            let _ = writeln!(
                out,
                "\n### Pass {}: `{}`\n\n| Value | Throughput | Spread | VRAM peak MB | Result |\n|---|---|---|---|---|",
                row.pass, row.knob
            );
        }
        let (t, s, v) = row.measured.as_ref().map_or_else(
            || ("-".to_owned(), "-".to_owned(), "-".to_owned()),
            |m| {
                (
                    format!("{:.1}", m.throughput),
                    format!("{:.1}", m.spread),
                    m.vram_peak_mb.to_string(),
                )
            },
        );
        let _ = writeln!(
            out,
            "| {} | {t} | {s} | {v} | {} |",
            if row.setting.is_empty() {
                "start"
            } else {
                &row.setting
            },
            fate_text(row)
        );
    }
}

fn fate_text(row: &TraceRow) -> String {
    match &row.fate {
        Fate::Start => verdict_of(row, "start"),
        Fate::Adopted => "adopted".to_owned(),
        Fate::NotBetter => "feasible, not better by twice the spread".to_owned(),
        Fate::Infeasible => verdict_of(row, "infeasible"),
        Fate::Skipped { reason } => format!("not run: {reason}"),
    }
}

fn verdict_of(row: &TraceRow, label: &str) -> String {
    match &row.measured {
        Some(m) if !m.feasible() => format!("{label}: {}", verdict(m)),
        _ => label.to_owned(),
    }
}
