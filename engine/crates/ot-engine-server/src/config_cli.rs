//! `ot-engine config check <file>` and `ot-engine config print --effective`.

use std::io::Write;
use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Args, Subcommand};
use ot_engine_config::{
    ConfigError, GpuFacts, LoadInputs, Loaded, ProcessEnv, ValueSource, WhisperLeaseSource,
    canonical, check_file_with, load_with,
};

use ot_engine_server::asr::whisper_sizer;
use ot_engine_server::card_rules::{CardRules, card_facts_system};
use ot_engine_server::image_tiers;

/// Exit code for a configuration that does not load or validate.
const EXIT_INVALID: u8 = 2;
/// Exit code for a valid configuration that still has pending values, under `--deny-pending`.
const EXIT_PENDING: u8 = 3;

/// The `config` subcommands.
#[derive(Debug, Subcommand)]
pub(crate) enum ConfigCommand {
    /// Validate a file as a layer over the built-in defaults (a profile file or an operator
    /// file). Exit 0 if valid, 2 if not; values waiting for a measurement row are reported.
    Check(CheckArgs),
    /// Print the effective configuration (defaults, profile, operator file, environment).
    Print(PrintArgs),
}

/// Arguments of `config check`.
#[derive(Debug, Args)]
pub(crate) struct CheckArgs {
    /// The TOML file to check.
    file: PathBuf,
    /// Exit 3 when any value is still pending a measurement row.
    #[arg(long)]
    deny_pending: bool,
}

/// Arguments of `config print`.
#[derive(Debug, Args)]
pub(crate) struct PrintArgs {
    /// Print the merged, validated configuration.
    #[arg(long, required = true)]
    effective: bool,
    /// Operator file to layer over the profile.
    #[arg(long)]
    operator_file: Option<PathBuf>,
    /// Resolve `gpu.profile = "auto"` against the card this process opens (CUDA ordinal 0, the
    /// one card the engine container sees), as `serve` does: what a running engine prints in
    /// `./opentr.sh engine config print --effective --opened-card`. Reads the card's name,
    /// memory, compute capability and SM count only; no context is created.
    #[arg(long, conflicts_with = "gpu_name")]
    opened_card: bool,
    /// Card name for profile auto-selection; without it (and without `--opened-card`) the `cpu`
    /// profile is chosen. The card is described by all four `--gpu-*` flags together.
    #[arg(long, requires_all = ["gpu_total_mb", "gpu_compute_capability", "gpu_sm_count"])]
    gpu_name: Option<String>,
    /// Card total memory, MB.
    #[arg(long, requires = "gpu_name")]
    gpu_total_mb: Option<u64>,
    /// Card compute capability, `<major>.<minor>` (`8.9`).
    #[arg(long, requires = "gpu_name", value_parser = parse_capability)]
    gpu_compute_capability: Option<(u32, u32)>,
    /// Card streaming multiprocessor count.
    #[arg(long, requires = "gpu_name")]
    gpu_sm_count: Option<u32>,
}

fn parse_capability(value: &str) -> Result<(u32, u32), String> {
    let (major, minor) = value
        .split_once('.')
        .ok_or_else(|| format!("`{value}` is not <major>.<minor>"))?;
    let number = |part: &str| {
        part.parse::<u32>()
            .map_err(|e| format!("`{value}` is not <major>.<minor>: {e}"))
    };
    Ok((number(major)?, number(minor)?))
}

/// Run a `config` subcommand, writing to the given streams.
pub(crate) fn run(command: &ConfigCommand, out: &mut dyn Write, err: &mut dyn Write) -> ExitCode {
    match command {
        ConfigCommand::Check(args) => check(args, out, err),
        ConfigCommand::Print(args) => print(args, out, err),
    }
}

fn check(args: &CheckArgs, out: &mut dyn Write, err: &mut dyn Write) -> ExitCode {
    match check_file_with(&args.file, whisper_sizer()) {
        Ok(loaded) => {
            if let Err(e) = CardRules::from_config(&loaded.config.gpu) {
                let _ = writeln!(err, "invalid configuration:\n{e}");
                return ExitCode::from(EXIT_INVALID);
            }
            let _ = report(&loaded, out);
            if args.deny_pending && !loaded.pending.is_empty() {
                let _ = writeln!(err, "{} value(s) still pending", loaded.pending.len());
                return ExitCode::from(EXIT_PENDING);
            }
            ExitCode::SUCCESS
        }
        Err(e) => invalid(&e, err),
    }
}

fn report(loaded: &Loaded, out: &mut dyn Write) -> std::io::Result<()> {
    writeln!(
        out,
        "ok: profile {} sha256 {}",
        loaded.profile, loaded.sha256
    )?;
    match (loaded.budget.committed_mb, loaded.budget.budget_mb) {
        (Some(used), Some(budget)) => {
            write!(out, "vram budget: {used} of {budget} MB committed")?;
            match loaded.budget.lazy_asr_mb {
                Some(asr) => writeln!(out, ", {} MB with the lazy Whisper loaded", used + asr)?,
                None => writeln!(out)?,
            }
        }
        _ => writeln!(out, "vram budget: not evaluated, a term is pending")?,
    }
    match &loaded.whisper_lease {
        WhisperLeaseSource::Dimensions(lease) => writeln!(
            out,
            "whisper lease: {} MB at its lane ({} MB weights + {} MB workspace, {} MB at one group), \
             from the export's dimensions",
            lease.largest_mb,
            lease.weights_mb,
            lease.workspace_mb(),
            lease.smallest_mb,
        )?,
        WhisperLeaseSource::Unsized(why) => {
            writeln!(
                out,
                "whisper lease: the profile's rows, the export is not sized: {why}"
            )?;
        }
        WhisperLeaseSource::Rows => {}
    }
    for p in &loaded.pending {
        writeln!(
            out,
            "pending M0 row {}: {} [{}]",
            p.row, p.key_path, p.layer
        )?;
    }
    for (key, source) in &loaded.config.gpu.class_sources {
        if *source != ValueSource::Provisional {
            continue;
        }
        match loaded.operator_values.get(key) {
            Some(layer) => writeln!(out, "derived, set by the {layer}: {key}")?,
            None => writeln!(out, "provisional (derived, not measured): {key}")?,
        }
    }
    Ok(())
}

fn print(args: &PrintArgs, out: &mut dyn Write, err: &mut dyn Write) -> ExitCode {
    let gpu = if args.opened_card {
        match card_facts_system(0) {
            Ok(facts) => facts,
            Err(e) => {
                let _ = writeln!(err, "cannot read the card for gpu.profile: {e}");
                return ExitCode::from(EXIT_INVALID);
            }
        }
    } else {
        match (
            args.gpu_name.clone(),
            args.gpu_total_mb,
            args.gpu_compute_capability,
            args.gpu_sm_count,
        ) {
            (Some(name), Some(total_mb), Some(compute_capability), Some(sm_count)) => {
                Some(GpuFacts {
                    name,
                    total_mb,
                    compute_capability,
                    sm_count,
                })
            }
            _ => None,
        }
    };
    let opened = if args.opened_card {
        gpu.as_ref().map(|g| g.name.clone())
    } else {
        None
    };
    let inputs = LoadInputs {
        operator_file: args.operator_file.as_deref(),
        env: &ProcessEnv,
        gpu,
    };
    match load_with(&inputs, whisper_sizer()) {
        Ok(loaded) => {
            if let Some(card) = opened
                && let Err(e) = image_tiers::check_built(loaded.config.gpu.kernel_tier, &card)
            {
                let _ = writeln!(err, "invalid configuration:\n{e}");
                return ExitCode::from(EXIT_INVALID);
            }
            if let Err(e) = CardRules::from_config(&loaded.config.gpu) {
                let _ = writeln!(err, "invalid configuration:\n{e}");
                return ExitCode::from(EXIT_INVALID);
            }
            let _ = write!(out, "{}", canonical(&loaded.config));
            ExitCode::SUCCESS
        }
        Err(e) => invalid(&e, err),
    }
}

fn invalid(error: &ConfigError, err: &mut dyn Write) -> ExitCode {
    let _ = writeln!(err, "invalid configuration:\n{error}");
    ExitCode::from(EXIT_INVALID)
}
