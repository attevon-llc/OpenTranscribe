//! `ot-engine models pull | convert | verify | lock | status | list`.
//!
//! `pull` is the only subcommand that opens a network connection; it runs from the model-download
//! step in a one-shot container. The others read and write files. An administrator's install from
//! the admin surface runs the same library steps in the serving process (`models::install`). Exit codes: 0 done, 1 the work failed (a
//! download, a mismatch, a state that is not `verified`), 2 bad input (a manifest that does not
//! parse, an unknown set), 3 a set whose licence is not accepted.

use std::io::{IsTerminal, Write};
use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Args, Subcommand};
use ot_engine_server::models::ModelsError;
use ot_engine_server::models::acceptance::{self, Method};
use ot_engine_server::models::convert;
use ot_engine_server::models::manifest::Manifest;
use ot_engine_server::models::provision::{self, State};
use ot_engine_server::models::pull::{self, PullOptions};

use crate::licence_cli;
use crate::models_tune;

/// The models root inside the engine containers.
const DEFAULT_ROOT: &str = "/models/engine";

/// The `models` subcommands.
#[derive(Debug, Subcommand)]
pub(crate) enum ModelsCommand {
    /// Record the acceptance of a set's licence (showing it first) without downloading the rest
    /// of the set: for a set that arrived by another route, such as an offline package.
    Accept(PullArgs),
    /// Download a set at its pinned revision into the models directory. A set whose manifest
    /// entry names a licence is downloaded only after its acceptance is on record.
    Pull(PullArgs),
    /// Make the files a set derives from its pulled ones (a pickle to safetensors), only as the
    /// manifest's pinned bytes.
    Convert(SetArgs),
    /// Re-hash a set against the manifest and write the provisioning marker.
    Verify(SetArgs),
    /// Take size and sha256 of a pulled set from disk into the manifest text.
    Lock(LockArgs),
    /// Print the provisioning state of a set; exit 0 only when it is `verified`.
    Status(SetArgs),
    /// Benchmark this card and write speakrs' CUDA tune file (`--set diar`). Needs the CUDA
    /// image and an idle card; see `models_tune.rs`.
    Tune(models_tune::TuneArgs),
    /// Print the name of every set in the manifest, one per line: what provisioning pulls.
    List(ListArgs),
    /// Re-hash a model's pulled native checkpoint (set `<model>-native`) against the manifest
    /// and convert it into the native runtime's layout
    /// (`<models root>/whisper-native/<model>/<revision>/`, `<revision>-i8/` for `--dtype i8`).
    #[cfg(feature = "whisper-cpu")]
    ExportWhisper(ExportArgs),
}

/// What every `models` subcommand needs.
#[derive(Debug, Args)]
pub(crate) struct SetArgs {
    /// The set, as named in the manifest.
    #[arg(long, default_value = "diar")]
    set: String,
    /// The models root (`<models volume>/engine`).
    #[arg(long, default_value = DEFAULT_ROOT)]
    models_dir: PathBuf,
    /// Read this manifest instead of the one compiled into the binary.
    #[arg(long)]
    manifest: Option<PathBuf>,
}

/// Arguments of `models pull`.
#[derive(Debug, Args)]
pub(crate) struct PullArgs {
    #[command(flatten)]
    set: SetArgs,
    /// Accept the set's licence without a prompt: `<licence id>@<first 12 hex of the version>`
    /// as `models list --gated` prints it. A script names the exact version it accepts.
    #[arg(long)]
    accept_licence: Option<String>,
    /// What the record says about how a typed acceptance was given.
    #[arg(long, value_enum, default_value = "download-script")]
    method: MethodArg,
}

/// `--method`: the recorded `method` of a typed acceptance.
#[derive(Debug, Clone, Copy, clap::ValueEnum)]
enum MethodArg {
    SetupScript,
    DownloadScript,
}

/// Arguments of `models export-whisper`.
#[cfg(feature = "whisper-cpu")]
#[derive(Debug, Args)]
pub(crate) struct ExportArgs {
    /// The model's engine id.
    #[arg(long, default_value = "whisper-large-v3-turbo")]
    model: String,
    /// The models root (`<models volume>/engine`).
    #[arg(long, default_value = DEFAULT_ROOT)]
    models_dir: PathBuf,
    /// Read this manifest instead of the one compiled into the binary.
    #[arg(long)]
    manifest: Option<PathBuf>,
    /// Storage type: f16 (every tensor FP16, what `native.weights = "f16"` serves) or i8 (the
    /// encoder's products INT8 W8A8, what `native.weights = "i8"` serves). Default: what the
    /// engine's built-in `native.weights` needs, the FP16 export and, when that default is "i8",
    /// the INT8 one beside it.
    #[arg(long, value_enum)]
    dtype: Option<ExportDtype>,
}

/// `--dtype` of `models export-whisper`: the storage types a deployment serves (the FP32 oracle
/// export is `ot-whisper-bench export-whisper --dtype f32`).
#[cfg(feature = "whisper-cpu")]
#[derive(Debug, Clone, Copy, clap::ValueEnum)]
enum ExportDtype {
    F16,
    I8,
}

#[cfg(feature = "whisper-cpu")]
impl From<ExportDtype> for ot_whisper::manifest::WeightDtype {
    fn from(d: ExportDtype) -> Self {
        match d {
            ExportDtype::F16 => Self::F16,
            ExportDtype::I8 => Self::I8,
        }
    }
}

/// Arguments of `models list`.
#[derive(Debug, Args)]
pub(crate) struct ListArgs {
    /// Read this manifest instead of the one compiled into the binary.
    #[arg(long)]
    manifest: Option<PathBuf>,
    /// Print the sets that need a licence accepted, not the ones that do not: `name`, the
    /// `--accept-licence` token, `accepted` or `pending`, and `present` or `absent` (whether the
    /// licence file is already on disk), tab-separated.
    #[arg(long)]
    gated: bool,
    /// Print the optional sets that need no licence (`optional = true`), one name per line:
    /// what a default install leaves out and an operator may ask for.
    #[arg(long, conflicts_with = "gated")]
    optional: bool,
    /// The models root, where acceptances are recorded (only `--gated` reads it).
    #[arg(long, default_value = DEFAULT_ROOT)]
    models_dir: PathBuf,
}

/// Arguments of `models lock`.
#[derive(Debug, Args)]
pub(crate) struct LockArgs {
    #[command(flatten)]
    set: SetArgs,
    /// Rewrite the manifest file given by `--manifest` in place instead of printing it.
    #[arg(long, requires = "manifest")]
    write: bool,
}

fn manifest_text(args: &SetArgs) -> Result<String, ModelsError> {
    match &args.manifest {
        Some(path) => std::fs::read_to_string(path)
            .map_err(|e| ModelsError::io(format!("reading {}", path.display()), e)),
        None => Ok(ot_engine_server::models::manifest::EMBEDDED.to_owned()),
    }
}

fn fail(err: &ModelsError) -> ExitCode {
    let _ = writeln!(std::io::stderr(), "{err}");
    ExitCode::from(match err {
        ModelsError::Manifest(_) | ModelsError::UnknownSet(_) => 2,
        ModelsError::LicenceNotAccepted { .. } => 3,
        _ => 1,
    })
}

/// Runs a `models` subcommand.
pub(crate) fn run(command: &ModelsCommand, out: &mut dyn Write) -> ExitCode {
    let result = match command {
        ModelsCommand::Pull(a) => pull_set(a, out),
        ModelsCommand::Accept(a) => accept_set(a, out),
        ModelsCommand::Convert(a) => convert_set(a, out),
        ModelsCommand::Verify(a) => verify_set(a, out),
        ModelsCommand::Lock(a) => lock_set(a, out),
        ModelsCommand::Status(a) => return status(a, out),
        ModelsCommand::Tune(a) => return models_tune::run(a, out),
        ModelsCommand::List(a) => list(a, out),
        #[cfg(feature = "whisper-cpu")]
        ModelsCommand::ExportWhisper(a) => export_set(a, out),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => fail(&e),
    }
}

fn load(args: &SetArgs) -> Result<Manifest, ModelsError> {
    Manifest::parse(&manifest_text(args)?)
}

/// Options and runtime shared by `pull` and `accept`, with the licence step already done.
fn accepted_runtime(
    pull_args: &PullArgs,
    manifest: &Manifest,
    out: &mut dyn Write,
) -> Result<(tokio::runtime::Runtime, PullOptions), ModelsError> {
    let args = &pull_args.set;
    let options = PullOptions::from_env();
    let rt = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|e| ModelsError::io("starting the runtime", e))?;
    let stdin = std::io::stdin();
    let consent = licence_cli::Consent {
        flag: pull_args.accept_licence.as_deref(),
        typed_method: match pull_args.method {
            MethodArg::SetupScript => Method::SetupScript,
            MethodArg::DownloadScript => Method::DownloadScript,
        },
        interactive: stdin.is_terminal() && std::io::stdout().is_terminal(),
    };
    let target = licence_cli::Target {
        root: &args.models_dir,
        manifest,
        name: &args.set,
    };
    licence_cli::ensure(
        &target,
        &mut || {
            rt.block_on(pull::pull_licence(
                &args.models_dir,
                manifest,
                &args.set,
                &options,
            ))
            .map(|_| ())
        },
        &consent,
        &mut stdin.lock(),
        out,
    )?;
    Ok((rt, options))
}

fn accept_set(pull_args: &PullArgs, out: &mut dyn Write) -> Result<(), ModelsError> {
    let manifest = load(&pull_args.set)?;
    if manifest.set(&pull_args.set.set)?.acceptance.is_none() {
        let _ = writeln!(out, "set `{}` has no licence to accept", pull_args.set.set);
        return Ok(());
    }
    accepted_runtime(pull_args, &manifest, out).map(|_| ())
}

fn pull_set(pull_args: &PullArgs, out: &mut dyn Write) -> Result<(), ModelsError> {
    let args = &pull_args.set;
    let manifest = load(args)?;
    let set = manifest.set(&args.set)?;
    let _ = writeln!(
        out,
        "pulling set `{}`: {} at {} (licence {}{})",
        args.set,
        set.repository,
        set.revision,
        set.license,
        if set.gated { ", gated" } else { ", ungated" }
    );
    let (rt, options) = accepted_runtime(pull_args, &manifest, out)?;
    let total: u64 = set.files.iter().map(|f| f.size).sum();
    let report = download_progress(&args.set, total);
    let cancel = std::sync::atomic::AtomicBool::new(false);
    let watch = pull::Watch {
        on_bytes: &report,
        cancel: &cancel,
    };
    let pulled = rt.block_on(pull::pull_watched(
        &args.models_dir,
        &manifest,
        &args.set,
        &options,
        &watch,
    ))?;
    let _ = writeln!(
        out,
        "downloaded {}, already present {}",
        pulled.downloaded.len(),
        pulled.skipped.len()
    );
    if pulled.unlocked {
        let _ = writeln!(
            out,
            "the manifest does not lock this set yet: nothing was checked. Run `models lock` \
             and commit the manifest before `verify` can pass."
        );
    }
    Ok(())
}

fn convert_set(args: &SetArgs, out: &mut dyn Write) -> Result<(), ModelsError> {
    let manifest = load(args)?;
    let done = convert::convert_set(&args.models_dir, &manifest, &args.set)?;
    if done.is_empty() {
        let _ = writeln!(out, "set `{}` has nothing to convert", args.set);
    }
    for c in done {
        let how = if c.already {
            "already converted"
        } else {
            "converted"
        };
        let _ = writeln!(out, "{}: {how}, the pinned bytes", c.name);
    }
    Ok(())
}

fn verify_set(args: &SetArgs, out: &mut dyn Write) -> Result<(), ModelsError> {
    let manifest = load(args)?;
    let verified = provision::verify(&args.models_dir, &manifest, &args.set)?;
    let _ = writeln!(
        out,
        "verified set `{}` at {}: {} files, marker {}",
        args.set,
        verified.revision,
        verified.files.len(),
        args.models_dir.join(provision::MARKER).display()
    );
    Ok(())
}

fn lock_set(args: &LockArgs, out: &mut dyn Write) -> Result<(), ModelsError> {
    let text = manifest_text(&args.set)?;
    let locked = provision::lock(&args.set.models_dir, &text, &args.set.set)?;
    match (&args.set.manifest, args.write) {
        (Some(path), true) => {
            std::fs::write(path, locked)
                .map_err(|e| ModelsError::io(format!("writing {}", path.display()), e))?;
            let _ = writeln!(out, "locked set `{}` in {}", args.set.set, path.display());
        }
        _ => {
            let _ = write!(out, "{locked}");
        }
    }
    Ok(())
}

#[cfg(feature = "whisper-cpu")]
fn export_set(args: &ExportArgs, out: &mut dyn Write) -> Result<(), ModelsError> {
    use ot_engine_server::models::export::{export_provisioned, export_whisper};

    let text = match &args.manifest {
        Some(path) => std::fs::read_to_string(path)
            .map_err(|e| ModelsError::io(format!("reading {}", path.display()), e))?,
        None => ot_engine_server::models::manifest::EMBEDDED.to_owned(),
    };
    let manifest = Manifest::parse(&text)?;
    let progress = export_progress(&args.model);
    let written = match args.dtype {
        Some(d) => {
            let dtype = d.into();
            vec![(
                dtype,
                export_whisper(&args.models_dir, &manifest, &args.model, dtype, &progress)?,
            )]
        }
        None => {
            let defaults = ot_engine_config::built_in()
                .map_err(|e| ModelsError::Export(format!("the built-in configuration: {e}")))?;
            export_provisioned(
                &args.models_dir,
                &manifest,
                &args.model,
                defaults.models.whisper_large_v3_turbo.native.weights,
                &progress,
            )?
        }
    };
    for (dtype, dir) in written {
        let _ = writeln!(
            out,
            "exported {} ({dtype:?}) to {}",
            args.model,
            dir.display()
        );
    }
    Ok(())
}

/// Progress lines of a download on stderr (`downloading <set>: 40% (640/1600 MB)`), one per tenth
/// of the set's pinned bytes (files already on disk with their pin count in full), so a first start
/// shows the download moving; stdout keeps the result lines.
fn download_progress(set: &str, total: u64) -> impl Fn(u64) + Send + Sync + use<'_> {
    let done = std::sync::atomic::AtomicU64::new(0);
    let shown = std::sync::atomic::AtomicU64::new(u64::MAX);
    move |n: u64| {
        let now = done.fetch_add(n, std::sync::atomic::Ordering::Relaxed) + n;
        let tenth = (now.min(total) * 10).checked_div(total).unwrap_or(10);
        if shown.swap(tenth, std::sync::atomic::Ordering::Relaxed) != tenth {
            let mb = |b: u64| b / 1_000_000;
            let _ = writeln!(
                std::io::stderr(),
                "downloading {set}: {}% ({}/{} MB)",
                tenth * 10,
                mb(now.min(total)),
                mb(total)
            );
        }
    }
}

/// Progress lines of an export on stderr (`exporting <model>: 40% (160/400 steps)`), one per
/// tenth, so a first start shows the conversion moving; stdout keeps the result lines.
#[cfg(feature = "whisper-cpu")]
fn export_progress(model: &str) -> impl Fn(u64, u64) + Sync + use<'_> {
    let shown = std::sync::atomic::AtomicU64::new(u64::MAX);
    move |done: u64, total: u64| {
        let tenth = (done * 10).checked_div(total).unwrap_or(0);
        if shown.swap(tenth, std::sync::atomic::Ordering::Relaxed) != tenth {
            let _ = writeln!(
                std::io::stderr(),
                "exporting {model}: {}% ({done}/{total} steps)",
                tenth * 10
            );
        }
    }
}

fn list(args: &ListArgs, out: &mut dyn Write) -> Result<(), ModelsError> {
    let text = match &args.manifest {
        Some(path) => std::fs::read_to_string(path)
            .map_err(|e| ModelsError::io(format!("reading {}", path.display()), e))?,
        None => ot_engine_server::models::manifest::EMBEDDED.to_owned(),
    };
    for (name, set) in &Manifest::parse(&text)?.sets {
        match (args.gated, set.acceptance_token()) {
            (true, Some(token)) => {
                let state = if acceptance::is_accepted(&args.models_dir, name, set) {
                    "accepted"
                } else {
                    "pending"
                };
                let present = if set
                    .licence_path(&args.models_dir)
                    .is_some_and(|p| p.is_file())
                {
                    "present"
                } else {
                    "absent"
                };
                let _ = writeln!(out, "{name}\t{token}\t{state}\t{present}");
            }
            (false, None) if set.optional == args.optional => {
                let _ = writeln!(out, "{name}");
            }
            _ => {}
        }
    }
    Ok(())
}

fn status(args: &SetArgs, out: &mut dyn Write) -> ExitCode {
    let manifest = match load(args) {
        Ok(m) => m,
        Err(e) => return fail(&e),
    };
    let status = provision::evaluate(&args.models_dir, &manifest, &args.set);
    let _ = writeln!(out, "{}", status.state.as_str());
    if !status.reason.is_empty() {
        let _ = writeln!(std::io::stderr(), "{}", status.reason);
    }
    if status.state == State::Verified {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
