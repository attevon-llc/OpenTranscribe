//! `ot-engine-bench tune`: argument parsing and the run from arguments to files.
//!
//! Exit codes: 0 done, 1 a run or a file failed, 2 bad input, 3 no configuration kept every
//! constraint.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use clap::{Args, ValueEnum};
use ot_engine_config::{EngineConfig, LoadInputs, Loaded, MapEnv, check_file, load, profile_text};
use sha2::{Digest, Sha256};

use super::cell::{CellCache, CellContext};
use super::constraints::{Constraints, DEFAULT_LIVE_KEYS};
use super::process::ProcessEvaluator;
use super::proposal::{self, Change};
use super::search::{Settings, TuneError, Tuner};
use super::space::{AsrModel, Knob};
use super::summary::{self, Run};

/// A model family whose knobs can be swept.
#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum)]
enum Family {
    Whisper,
    Parakeet,
    Speakrs,
}

impl Family {
    fn owns(self, knob: Knob) -> bool {
        match knob {
            Knob::Shape(m) | Knob::Delay(m) | Knob::LiveOpen(m) => {
                matches!(
                    (self, m),
                    (Self::Whisper, AsrModel::Whisper) | (Self::Parakeet, AsrModel::Parakeet)
                )
            }
            Knob::DiarUnit | Knob::DiarDelay | Knob::EmbedUnit | Knob::EmbedDelay => {
                self == Self::Speakrs
            }
        }
    }
}

/// Arguments of `tune`.
#[derive(Debug, Args)]
pub struct TuneArgs {
    /// The shipped profile to start from (`rtx3080ti-12g`, `a6000-48g`, ...).
    #[arg(long)]
    profile: String,
    /// Name of the proposed profile (its file is `<out>/<name>.toml`); the starting one's by
    /// default.
    #[arg(long)]
    name: Option<String>,
    /// An operator file layered over the profile, to resolve values it leaves pending or to
    /// shrink a residency for a small card.
    #[arg(long)]
    operator_file: Option<PathBuf>,
    /// Run under this VRAM budget instead of the profile's: the 4 GB mode, together with a
    /// ballast that really holds the rest of the card.
    #[arg(long)]
    vram_budget_mb: Option<u64>,
    /// The `ot-load-mix/v1` file the cell runner plays.
    #[arg(long)]
    mix: PathBuf,
    /// The cell runner (see `tune::process`): one process per run.
    #[arg(long)]
    cell_runner: PathBuf,
    /// A fixed argument for the cell runner; repeatable.
    #[arg(long = "cell-arg", allow_hyphen_values = true)]
    cell_args: Vec<OsString>,
    /// Where the proposed profile, `tuning.json`, `tuning.md` and the cell cache go. A re-run
    /// with the same directory resumes.
    #[arg(long)]
    out: PathBuf,
    /// Length of one run, seconds; the finalists run at double.
    #[arg(long, default_value_t = 120)]
    seconds: u64,
    /// Runs per cell (at least 2: the spread between them is the noise floor).
    #[arg(long, default_value_t = 2, value_parser = clap::value_parser!(u32).range(2..))]
    runs: u32,
    /// Wall-clock cap on the descent, minutes; the confirmation runs regardless.
    #[arg(long)]
    budget_min: Option<u64>,
    /// Finalists confirmed at double length.
    #[arg(long, default_value_t = 3)]
    confirm_top: usize,
    /// Most passes over the knobs.
    #[arg(long, default_value_t = 4)]
    max_passes: u32,
    /// The model families to sweep.
    #[arg(long, value_enum, value_delimiter = ',', default_values_t = [Family::Whisper, Family::Parakeet, Family::Speakrs])]
    models: Vec<Family>,
    /// The thresholds file the live bounds are read from.
    #[arg(
        long,
        default_value = "docs/results/benchmark-corpus/parity_thresholds.json"
    )]
    thresholds: PathBuf,
    /// A live row whose p95 must hold; repeatable. Defaults to the four rows batching moves.
    #[arg(long = "live-key")]
    live_keys: Vec<String>,
}

/// Why a run could not start or finish, with the exit code it maps to.
#[derive(Debug, thiserror::Error)]
enum Failure {
    #[error("{0}")]
    Input(String),
    #[error("{0}")]
    Io(String),
    #[error(transparent)]
    Tune(#[from] TuneError),
}

impl Failure {
    fn code(&self) -> u8 {
        match self {
            Self::Io(_) => 1,
            Self::Input(_) => 2,
            Self::Tune(TuneError::NoFeasible(_)) => 3,
            Self::Tune(TuneError::BudgetPending) => 2,
            Self::Tune(TuneError::Cell(_)) => 1,
        }
    }
}

fn input(what: &str, e: impl std::fmt::Display) -> Failure {
    Failure::Input(format!("{what}: {e}"))
}

fn io(path: &Path, e: impl std::fmt::Display) -> Failure {
    Failure::Io(format!("{}: {e}", path.display()))
}

/// Run `tune`.
pub fn run(args: &TuneArgs, out: &mut dyn Write, err: &mut dyn Write) -> ExitCode {
    match tune(args, out) {
        Ok(()) => ExitCode::SUCCESS,
        Err(failure) => {
            let _ = writeln!(err, "tune: {failure}");
            ExitCode::from(failure.code())
        }
    }
}

fn load_with(env: BTreeMap<String, String>, operator: Option<&Path>) -> Result<Loaded, Failure> {
    load(&LoadInputs {
        operator_file: operator,
        env: &MapEnv(env),
        gpu: None,
    })
    .map_err(|e| input("configuration", e))
}

fn profile_env(args: &TuneArgs, with_budget: bool) -> BTreeMap<String, String> {
    let mut env = BTreeMap::from([("OT_ENGINE__GPU__PROFILE".to_owned(), args.profile.clone())]);
    if let (true, Some(mb)) = (with_budget, args.vram_budget_mb) {
        env.insert("OT_ENGINE__GPU__VRAM_BUDGET_MB".to_owned(), mb.to_string());
    }
    env
}

fn constraints(args: &TuneArgs) -> Result<Constraints, Failure> {
    let text = std::fs::read_to_string(&args.thresholds).map_err(|e| input("thresholds", e))?;
    let keys: Vec<&str> = if args.live_keys.is_empty() {
        DEFAULT_LIVE_KEYS.to_vec()
    } else {
        args.live_keys.iter().map(String::as_str).collect()
    };
    Constraints::from_thresholds(&text, &keys).map_err(|e| input("thresholds", e))
}

fn sha256_hex(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn tune(args: &TuneArgs, out: &mut dyn Write) -> Result<(), Failure> {
    let constraints = constraints(args)?;
    let mix_id = sha256_hex(&std::fs::read(&args.mix).map_err(|e| input("mix", e))?);
    let text = profile_text(&args.profile).ok_or_else(|| {
        Failure::Input(format!(
            "`{}` is not a shipped or derived profile",
            args.profile
        ))
    })?;
    let shipped = load_with(profile_env(args, false), None)?;
    let start = load_with(profile_env(args, true), args.operator_file.as_deref())?;
    start
        .require_resolved()
        .map_err(|e| input("starting configuration still has pending values", e))?;
    let name = args.name.as_deref().unwrap_or(&args.profile);

    std::fs::create_dir_all(&args.out).map_err(|e| io(&args.out, e))?;
    let mut evaluator = ProcessEvaluator::new(
        args.cell_runner.clone(),
        args.cell_args.clone(),
        args.mix.clone(),
        args.out.join("runs"),
    );
    let settings = Settings {
        seconds: args.seconds,
        budget: args.budget_min.map(|m| Duration::from_secs(m * 60)),
        confirm_top: args.confirm_top,
        max_passes: args.max_passes,
        knobs: Knob::all()
            .into_iter()
            .filter(|k| args.models.iter().any(|f| f.owns(*k)))
            .collect(),
    };
    let ctx = CellContext {
        mix_id: mix_id.clone(),
        runs: args.runs,
    };
    let cache = CellCache::new(&args.out.join("cells"));
    let outcome =
        Tuner::new(&mut evaluator, cache, ctx, constraints.clone(), settings).run(&start.config)?;

    let changes = proposal::changes(&shipped.config, &outcome.best_config)
        .map_err(|e| input("proposal", e))?;
    let profile_path = args.out.join(format!("{name}.toml"));
    write_profile(&profile_path, &text, &changes, &outcome.best_config)?;
    let budget_mb = start
        .config
        .gpu
        .vram_budget_mb
        .value()
        .copied()
        .unwrap_or(0);
    let run = Run {
        profile: &args.profile,
        name,
        mix_id: &mix_id,
        vram_budget_mb: budget_mb,
        seconds: args.seconds,
        runs: args.runs,
        constraints: &constraints,
    };
    let json = summary::json(&run, &outcome, &changes).map_err(|e| input("report", e))?;
    write_file(&args.out.join("tuning.json"), &json)?;
    write_file(
        &args.out.join("tuning.md"),
        &summary::markdown(&run, &outcome, &changes),
    )?;
    let _ = writeln!(
        out,
        "tuned {name}: {:.1} audio-s/s (start {:.1}); {} value(s) changed; wrote {}",
        outcome.best.confirmed.throughput,
        outcome.base.throughput,
        changes.len(),
        profile_path.display()
    );
    Ok(())
}

fn write_file(path: &Path, text: &str) -> Result<(), Failure> {
    std::fs::write(path, text).map_err(|e| io(path, e))
}

/// Write the proposed profile and prove it loads, through `check_file`, to the tuned
/// configuration.
fn write_profile(
    path: &Path,
    base_text: &str,
    changes: &[Change],
    tuned: &EngineConfig,
) -> Result<(), Failure> {
    let text = proposal::apply(base_text, changes, &|c| {
        format!(
            "ot-engine-bench tune: {} (was {})",
            c.value,
            c.was
                .as_ref()
                .map_or_else(|| "unset".to_owned(), ToString::to_string)
        )
    })
    .map_err(|e| input("proposal", e))?;
    write_file(path, &text)?;
    let mut loaded = check_file(path)
        .map_err(|e| Failure::Io(format!("the proposed profile fails `config check`: {e}")))?
        .config;
    loaded.gpu.profile.clone_from(&tuned.gpu.profile);
    if &loaded != tuned {
        return Err(Failure::Io(format!(
            "{} does not load to the tuned configuration",
            path.display()
        )));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::os::unix::fs::PermissionsExt;

    use ot_engine_config::Resolvable;

    use super::*;

    fn shipped() -> EngineConfig {
        load_with(
            BTreeMap::from([(
                "OT_ENGINE__GPU__PROFILE".to_owned(),
                "rtx3080ti-12g".to_owned(),
            )]),
            None,
        )
        .unwrap()
        .config
    }

    #[test]
    fn proposed_profile_validates() {
        let dir = tempfile::tempdir().unwrap();
        let from = shipped();
        let mut tuned = from.clone();
        tuned.models.whisper_large_v3_turbo.batching.max_batch = Resolvable::Value(24);
        tuned
            .models
            .whisper_large_v3_turbo
            .batching
            .preferred_batch_sizes = Resolvable::Value(vec![24]);
        tuned
            .models
            .parakeet_tdt_0_6b_v3
            .batching
            .max_queue_delay_us = Resolvable::Value(2_000);
        let changes = proposal::changes(&from, &tuned).unwrap();
        let path = dir.path().join("proposed.toml");
        write_profile(
            &path,
            &profile_text("rtx3080ti-12g").unwrap(),
            &changes,
            &tuned,
        )
        .unwrap();
        // The engine's own `config check` loads it, to the tuned configuration.
        let loaded = check_file(&path).unwrap();
        assert_eq!(
            loaded
                .config
                .models
                .whisper_large_v3_turbo
                .batching
                .max_batch
                .value(),
            Some(&24)
        );
    }

    #[test]
    fn a_profile_that_does_not_load_to_the_tuned_config_is_refused() {
        let dir = tempfile::tempdir().unwrap();
        let from = shipped();
        let mut tuned = from.clone();
        tuned.models.whisper_large_v3_turbo.batching.max_batch = Resolvable::Value(24);
        tuned
            .models
            .whisper_large_v3_turbo
            .batching
            .preferred_batch_sizes = Resolvable::Value(vec![24]);
        // The change list leaves out one of the two edits.
        let mut changes = proposal::changes(&from, &tuned).unwrap();
        changes.retain(|c| !c.key().ends_with("preferred_batch_sizes"));
        let err = write_profile(
            &dir.path().join("p.toml"),
            &profile_text("rtx3080ti-12g").unwrap(),
            &changes,
            &tuned,
        );
        assert!(err.is_err());
    }

    /// A runner that always reports 100 audio-s/s: nothing can beat the start, so the profile
    /// comes back unchanged and every file is written.
    #[test]
    fn a_whole_run_writes_the_profile_and_both_reports() {
        let dir = tempfile::tempdir().unwrap();
        let runner = dir.path().join("runner.sh");
        std::fs::write(
            &runner,
            "#!/bin/sh\nwhile [ $# -gt 0 ]; do case \"$1\" in --out) out=\"$2\";; esac; shift; done\n\
             printf '%s' '{\"schema\":\"ot-tune-cell/v1\",\"audio_s_per_s\":100.0,\"live_sessions\":0,\"live\":{},\"vram_peak_mb\":9000,\"oom_events\":0,\"resource_exhausted\":0}' > \"$out\"\n",
        )
        .unwrap();
        std::fs::set_permissions(&runner, std::fs::Permissions::from_mode(0o755)).unwrap();
        let mix = dir.path().join("mix.json");
        std::fs::write(&mix, "{}").unwrap();
        let out_dir = dir.path().join("out");
        let args = TuneArgs {
            profile: "rtx3080ti-12g".to_owned(),
            name: Some("proposed".to_owned()),
            operator_file: None,
            vram_budget_mb: None,
            mix,
            cell_runner: runner,
            cell_args: Vec::new(),
            out: out_dir.clone(),
            seconds: 1,
            runs: 2,
            budget_min: None,
            confirm_top: 3,
            max_passes: 2,
            models: vec![Family::Speakrs],
            thresholds: Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../../docs/results/benchmark-corpus/parity_thresholds.json"),
            live_keys: Vec::new(),
        };
        let mut stdout = Vec::new();
        tune(&args, &mut stdout).unwrap();
        for file in ["proposed.toml", "tuning.json", "tuning.md"] {
            assert!(out_dir.join(file).is_file(), "{file}");
        }
        let json: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(out_dir.join("tuning.json")).unwrap())
                .unwrap();
        assert_eq!(json["schema"], "ot-tuning/v1");
        assert!(check_file(&out_dir.join("proposed.toml")).is_ok());
        assert!(
            String::from_utf8(stdout)
                .unwrap()
                .contains("0 value(s) changed")
        );
    }
}
