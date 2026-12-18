//! `ot-engine serve`, `healthcheck` and `selftest`.

use std::io::Write;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::process::ExitCode;

use clap::Args;
use ot_engine_config::{
    ConfigError, LoadInputs, Loaded, ProcessEnv, WhisperLeaseSource, load_with,
};
use ot_engine_server::asr::whisper_sizer;
use ot_engine_server::card_rules::card_facts_system;
use ot_engine_server::cpu::CpuBudget;
use ot_engine_server::image_tiers;
use ot_engine_server::selftest::{self, SelftestCtx};
use ot_engine_server::settings::Settings;
use ot_engine_server::{healthcheck, logging, mirror, routes, secret::Secret, serve};

/// Exit code of a configuration that does not load, has pending values, or does not fit.
const EXIT_CONFIG: u8 = 2;

/// Arguments shared by every command that loads the configuration.
#[derive(Debug, Args)]
pub(crate) struct ConfigArgs {
    /// Operator file layered over the profile (`<models volume>/engine/engine.toml`).
    #[arg(long)]
    operator_file: Option<PathBuf>,
}

/// Arguments of `serve`.
#[derive(Debug, Args)]
pub(crate) struct ServeArgs {
    #[command(flatten)]
    config: ConfigArgs,
}

/// Arguments of `healthcheck`.
#[derive(Debug, Args)]
pub(crate) struct HealthcheckArgs {
    #[command(flatten)]
    config: ConfigArgs,
    /// Address to check instead of the configured `server.http_bind` (on loopback).
    #[arg(long)]
    addr: Option<SocketAddr>,
    /// Check `/readyz` (models verified) instead of `/healthz` (process serving).
    #[arg(long)]
    ready: bool,
}

/// Arguments of `selftest`.
#[derive(Debug, Args)]
pub(crate) struct SelftestArgs {
    #[command(flatten)]
    config: ConfigArgs,
    /// List the cases instead of running them.
    #[arg(long)]
    list: bool,
    /// Run only this case.
    name: Option<String>,
}

/// Which card `gpu.profile = "auto"` is resolved against.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Card {
    /// The card the engine opens (CUDA ordinal 0, the one card its container sees).
    Opened,
    /// None: the command only needs the listener address, so it never touches the driver
    /// (`healthcheck` runs every 30 s inside the serving container).
    NotRead,
}

fn load_config(args: &ConfigArgs, card: Card) -> Result<Loaded, ConfigError> {
    let gpu = match card {
        Card::Opened => card_facts_system(0).map_err(|e| {
            ConfigError::Profile(format!("cannot read the card for gpu.profile: {e}"))
        })?,
        Card::NotRead => None,
    };
    let card = gpu.as_ref().map(|g| g.name.clone());
    let loaded = load_with(
        &LoadInputs {
            operator_file: args.operator_file.as_deref(),
            env: &ProcessEnv,
            gpu,
        },
        whisper_sizer(),
    )?;
    if let Some(card) = card {
        image_tiers::check_built(loaded.config.gpu.kernel_tier, &card)
            .map_err(ConfigError::Profile)?;
    }
    Ok(loaded)
}

fn settings(
    args: &ConfigArgs,
    require_resolved: bool,
    card: Card,
) -> Result<(Loaded, Settings), ExitCode> {
    let fail = |e: &dyn std::fmt::Display| {
        let _ = writeln!(std::io::stderr(), "invalid configuration:\n{e}");
        ExitCode::from(EXIT_CONFIG)
    };
    let loaded = load_config(args, card).map_err(|e| fail(&e))?;
    if require_resolved {
        loaded.require_resolved().map_err(|e| fail(&e))?;
    }
    let settings = Settings::from_loaded(&loaded).map_err(|e| fail(&e))?;
    Ok((loaded, settings))
}

/// The runtime under the CPU budget, on a thread already at the budget's niceness (both before
/// any other thread starts, so every thread inherits the niceness). The VAD's own threads are
/// built first, so they keep the niceness the process started with (`ot_engine_server::cpu`).
fn runtime(budget: &CpuBudget) -> Result<tokio::runtime::Runtime, ExitCode> {
    ot_engine_server::cpu::reserve_vad_threads(budget).map_err(|e| {
        let _ = writeln!(std::io::stderr(), "cannot start the VAD threads: {e}");
        ExitCode::FAILURE
    })?;
    let nice = budget.lower_priority().map_err(|e| {
        let _ = writeln!(std::io::stderr(), "cannot lower the priority: {e}");
        ExitCode::FAILURE
    })?;
    let rt = budget.runtime().map_err(|e| {
        let _ = writeln!(std::io::stderr(), "cannot start the runtime: {e}");
        ExitCode::FAILURE
    })?;
    tracing::info!(profile = ?budget.profile, threads = budget.cores.get(), nice, "cpu budget");
    Ok(rt)
}

/// `serve`: refuses a configuration with pending values, then serves until SIGTERM.
pub(crate) fn serve(args: &ServeArgs) -> ExitCode {
    let (loaded, settings) = match settings(&args.config, true, Card::Opened) {
        Ok(s) => s,
        Err(code) => return code,
    };
    // Held to the end of `serve`: its drop flushes the last spans.
    let _trace = logging::init(settings.log_format);
    if let WhisperLeaseSource::Unsized(why) = &loaded.whisper_lease {
        tracing::warn!(
            reason = %why,
            "the Whisper lease is the profile's vram rows: the export at native.dir cannot be sized"
        );
    }
    let rt = match runtime(&settings.cpu) {
        Ok(rt) => rt,
        Err(code) => return code,
    };
    rt.block_on(async {
        let secret = match Secret::read(&settings.secret_file).await {
            Ok(s) => s,
            Err(e) => {
                tracing::error!(error = %e, "cannot start");
                return ExitCode::FAILURE;
            }
        };
        // Before any model loads: the weights and the kernel cache come from the mirror, if any.
        let mirror =
            match mirror::boot(&settings.config.mirror, &settings.config.fleet.family).await {
                Ok(m) => m,
                Err(e) => {
                    tracing::error!(error = %e, "cannot start: model mirror");
                    return ExitCode::FAILURE;
                }
            };
        match serve::bind(settings, secret, routes::register).await {
            Ok(bound) => {
                // The models are loaded, so a cold start's kernels are compiled by now.
                mirror.publish_in_background();
                let exit = bound.run(serve::shutdown_signal()).await;
                ExitCode::from(u8::try_from(exit.code()).unwrap_or(1))
            }
            Err(e) => {
                tracing::error!(error = %e, "cannot start");
                ExitCode::FAILURE
            }
        }
    })
}

/// [`settings`] without reporting a failure: the first, card-less try of [`cheap_then_card`].
fn settings_quiet(args: &ConfigArgs, card: Card) -> Result<(Loaded, Settings), ()> {
    let loaded = load_config(args, card).map_err(drop)?;
    let settings = Settings::from_loaded(&loaded).map_err(drop)?;
    Ok((loaded, settings))
}

/// The healthcheck's configuration (it needs only the listener). It runs every 15 s, so it
/// resolves the configuration without touching the driver first; only when that does not
/// validate does it resolve it again against the opened card, as `serve` did. A value that holds
/// only under the card's profile (an environment override such as
/// `OT_ENGINE__GPU__RESERVED_EXTERNAL_MB`, over budget for the `cpu` profile's zero) made every
/// healthcheck fail on a serving engine.
fn cheap_then_card<T, E>(
    cheap: impl FnOnce() -> Result<T, ()>,
    with_card: impl FnOnce() -> Result<T, E>,
) -> Result<T, E> {
    cheap().or_else(|()| with_card())
}

/// `healthcheck`: 0 when the engine answers 200, 1 otherwise.
pub(crate) fn healthcheck(args: &HealthcheckArgs) -> ExitCode {
    let addr = match args.addr {
        Some(a) => a,
        None => match cheap_then_card(
            || settings_quiet(&args.config, Card::NotRead),
            || settings(&args.config, false, Card::Opened),
        ) {
            Ok((_, s)) => healthcheck::loopback(s.http_bind),
            Err(code) => return code,
        },
    };
    let path = if args.ready { "/readyz" } else { "/healthz" };
    let rt = match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    {
        Ok(rt) => rt,
        Err(_) => return ExitCode::FAILURE,
    };
    match rt.block_on(healthcheck::get_status(addr, path)) {
        Ok(status) if status.is_success() => ExitCode::SUCCESS,
        Ok(status) => {
            let _ = writeln!(std::io::stderr(), "{path} answered {status}");
            ExitCode::FAILURE
        }
        Err(e) => {
            let _ = writeln!(std::io::stderr(), "{e}");
            ExitCode::FAILURE
        }
    }
}

/// `selftest`: 0 when every case passes.
pub(crate) fn selftest(args: &SelftestArgs) -> ExitCode {
    let mut out = std::io::stdout();
    if args.list {
        selftest::list(&mut out);
        return ExitCode::SUCCESS;
    }
    let (loaded, settings) = match settings(&args.config, false, Card::Opened) {
        Ok(s) => s,
        Err(code) => return code,
    };
    let ctx = SelftestCtx {
        loaded: &loaded,
        settings: &settings,
    };
    if selftest::run(&ctx, args.name.as_deref(), &mut out) {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}

#[cfg(test)]
mod tests {
    use std::cell::Cell;

    use super::cheap_then_card;

    #[test]
    fn the_card_is_read_only_when_the_cheap_resolution_fails() {
        let read = Cell::new(0);
        let card = || {
            read.set(read.get() + 1);
            Ok::<_, u8>("card")
        };
        assert_eq!(cheap_then_card(|| Ok("cheap"), card), Ok("cheap"));
        assert_eq!(
            read.get(),
            0,
            "a valid card-less configuration never reads the card"
        );
        assert_eq!(cheap_then_card(|| Err(()), card), Ok("card"));
        assert_eq!(read.get(), 1);
        assert_eq!(cheap_then_card(|| Err(()), || Err::<&str, u8>(2)), Err(2));
    }
}
