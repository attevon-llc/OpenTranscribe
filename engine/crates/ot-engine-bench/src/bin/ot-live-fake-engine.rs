//! `ot-live-fake-engine --script events.jsonl [--listen 127.0.0.1:0]`: the scripted protocol-v1
//! server of `ot_engine_bench::fake_engine`. Prints `listening ws://<addr>/v1/live` once bound.

use std::net::SocketAddr;
use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::Arc;

use clap::Parser;
use ot_engine_bench::fake_engine::{Script, serve};
use tokio::net::TcpListener;

#[derive(Debug, Parser)]
#[command(
    version,
    about = "A scripted /v1/live server for tests; verifies nothing but the subprotocol"
)]
struct Args {
    /// JSON lines: {"at_audio_ms": N, "delay_ms": D, "event": {...}}.
    #[arg(long)]
    script: PathBuf,
    /// Address to listen on.
    #[arg(long, default_value = "127.0.0.1:0")]
    listen: SocketAddr,
}

#[tokio::main]
async fn main() -> ExitCode {
    let args = Args::parse();
    match run(&args).await {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("ot-live-fake-engine: {message}");
            ExitCode::FAILURE
        }
    }
}

async fn run(args: &Args) -> Result<(), String> {
    let text = std::fs::read_to_string(&args.script)
        .map_err(|e| format!("reading {}: {e}", args.script.display()))?;
    let script = Arc::new(Script::parse(&text)?);
    let listener = TcpListener::bind(args.listen)
        .await
        .map_err(|e| e.to_string())?;
    let addr = listener.local_addr().map_err(|e| e.to_string())?;
    println!("listening ws://{addr}/v1/live");
    serve(listener, script).await.map_err(|e| e.to_string())
}
