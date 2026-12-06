//! `ot-engine serve`, `healthcheck` and `selftest`.

use std::io::Write;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::process::ExitCode;

use clap::Args;
use ot_engine_config::{ConfigError, LoadInputs, Loaded, ProcessEnv, load};
use ot_engine_server::selftest::{self, SelftestCtx};
use ot_engine_server::settings::Settings;
use ot_engine_server::{healthcheck, logging, routes, secret::Secret, serve};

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

fn load_config(args: &ConfigArgs) -> Result<Loaded, ConfigError> {
    // The card's facts come from the GPU host layer (L1-G2a); until it lands, `auto` resolves
    // as on a machine without a GPU.
    load(&LoadInputs {
        operator_file: args.operator_file.as_deref(),
        env: &ProcessEnv,
        gpu: None,
    })
}

fn settings(args: &ConfigArgs, require_resolved: bool) -> Result<(Loaded, Settings), ExitCode> {
    let fail = |e: &dyn std::fmt::Display| {
        let _ = writeln!(std::io::stderr(), "invalid configuration:\n{e}");
        ExitCode::from(EXIT_CONFIG)
    };
    let loaded = load_config(args).map_err(|e| fail(&e))?;
    if require_resolved {
        loaded.require_resolved().map_err(|e| fail(&e))?;
    }
    let settings = Settings::from_loaded(&loaded).map_err(|e| fail(&e))?;
    Ok((loaded, settings))
}

fn runtime() -> Result<tokio::runtime::Runtime, ExitCode> {
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .map_err(|e| {
            let _ = writeln!(std::io::stderr(), "cannot start the runtime: {e}");
            ExitCode::FAILURE
        })
}

/// `serve`: refuses a configuration with pending values, then serves until SIGTERM.
pub(crate) fn serve(args: &ServeArgs) -> ExitCode {
    let (_loaded, settings) = match settings(&args.config, true) {
        Ok(s) => s,
        Err(code) => return code,
    };
    logging::init(settings.log_format);
    let rt = match runtime() {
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
        match serve::bind(settings, secret, routes::register).await {
            Ok(bound) => {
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

/// `healthcheck`: 0 when the engine answers 200, 1 otherwise.
pub(crate) fn healthcheck(args: &HealthcheckArgs) -> ExitCode {
    let addr = match args.addr {
        Some(a) => a,
        None => match settings(&args.config, false) {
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
    let (loaded, settings) = match settings(&args.config, false) {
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
