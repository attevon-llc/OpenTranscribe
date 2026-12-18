//! `ot-batch-fake-engine serve --operator-file engine.toml`: the fake batch engine of
//! `ot_engine_bench::fake_batch`, started the way `ot-engine serve` is, for the cell runner's
//! tests. It listens where the configuration says (`server.http_bind`, `server.grpc_bind`) and
//! reads the internal secret from `auth.internal_secret_file`.

use std::collections::BTreeMap;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use clap::{Parser, Subcommand};
use ot_engine_bench::fake_batch::Fake;
use ot_engine_config::{LoadInputs, MapEnv, load};
use tokio::signal::unix::{SignalKind, signal};
use tonic::transport::server::TcpIncoming;

#[derive(Debug, Parser)]
#[command(
    version,
    about = "A fake batch engine for tests: gRPC Jobs/Admin, /readyz, /metrics; no models"
)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Debug, Subcommand)]
enum Command {
    /// Serve until SIGTERM, then exit 0.
    Serve(ServeArgs),
}

#[derive(Debug, clap::Args)]
struct ServeArgs {
    /// The engine configuration (listeners and secret file are read from it).
    #[arg(long)]
    operator_file: PathBuf,
    /// A JSON list of exposition texts: the n-th scrape of `/metrics` ends with the n-th.
    #[arg(long)]
    scrape_script: Option<PathBuf>,
    /// Refuse every n-th job with RESOURCE_EXHAUSTED (0: never).
    #[arg(long, default_value_t = 0)]
    exhaust_every: u64,
    /// Milliseconds each job takes.
    #[arg(long, default_value_t = 50)]
    job_ms: u64,
}

#[tokio::main]
async fn main() -> ExitCode {
    let Command::Serve(args) = Cli::parse().command;
    match serve(&args).await {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("ot-batch-fake-engine: {message}");
            ExitCode::FAILURE
        }
    }
}

async fn serve(args: &ServeArgs) -> Result<(), String> {
    let loaded = load(&LoadInputs {
        operator_file: Some(&args.operator_file),
        env: &MapEnv(BTreeMap::new()),
        gpu: None,
    })
    .map_err(|e| format!("configuration: {e}"))?;
    // What a test reads in the log to see which configuration the runner handed the engine.
    eprintln!("live.control_url={}", loaded.config.live.control_url);
    let secret = std::fs::read_to_string(&loaded.config.auth.internal_secret_file)
        .map_err(|e| format!("secret file: {e}"))?;
    let scrapes: Vec<String> = match &args.scrape_script {
        Some(path) => serde_json::from_str(
            &std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?,
        )
        .map_err(|e| format!("{}: {e}", path.display()))?,
        None => Vec::new(),
    };
    let fake = Fake::new(secret, Duration::from_millis(args.job_ms))
        .with_scrapes(scrapes)
        .with_exhaust_every(args.exhaust_every);
    let parse = |what: &str, bind: &str| -> Result<SocketAddr, String> {
        bind.parse().map_err(|e| format!("{what} `{bind}`: {e}"))
    };
    let http = parse("server.http_bind", &loaded.config.server.http_bind)?;
    let grpc = parse("server.grpc_bind", &loaded.config.server.grpc_bind)?;
    let mut term = signal(SignalKind::terminate()).map_err(|e| e.to_string())?;
    let (stop_tx, stop_rx) = tokio::sync::watch::channel(false);
    let stopped = |mut rx: tokio::sync::watch::Receiver<bool>| async move {
        let _ = rx.wait_for(|stop| *stop).await;
    };

    // Both ports are bound before either answers: a gRPC port somebody else holds must stop
    // the engine here, not leave it "ready" over HTTP while its gRPC calls reach a stranger.
    let grpc_listener = tokio::net::TcpListener::bind(grpc)
        .await
        .map_err(|e| format!("server.grpc_bind {grpc}: {e}"))?;
    let listener = tokio::net::TcpListener::bind(http)
        .await
        .map_err(|e| format!("server.http_bind {http}: {e}"))?;
    let router = fake.http();
    let http_stop = stopped(stop_rx.clone());
    let http_task = tokio::spawn(async move {
        axum::serve(listener, router)
            .with_graceful_shutdown(http_stop)
            .await
    });
    let grpc_task = tokio::spawn(
        tonic::transport::Server::builder()
            .add_service(fake.admin())
            .add_service(fake.jobs())
            .serve_with_incoming_shutdown(TcpIncoming::from(grpc_listener), stopped(stop_rx)),
    );
    term.recv().await;
    let _ = stop_tx.send(true);
    let _ = http_task.await;
    let _ = grpc_task.await;
    eprintln!("drained");
    Ok(())
}
