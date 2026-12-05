//! `ot-engine client topk-bench`: times the top-k kernels (M1 row E9) and writes JSON.
//!
//! ```text
//! CUDA_VISIBLE_DEVICES=1 ot-engine client topk-bench \
//!     [--q 1,8,32] [--n 1000,10000,100000] [--k 1,2,8] [--warmup 20] [--rounds 200] [--out FILE]
//! ```
//!
//! The defaults are the S10 grid. The card is chosen through the GPU host layer's
//! `DeviceSelection` with host card 0 refused (root CLAUDE.md), so the command fails unless
//! the visibility variables prove the ordinal is another card. The JSON goes to `--out` or
//! stdout; the coordinator stores it as `docs/benchmark-results/v080/wave1/topk.json`.

use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::Arc;

use clap::{Args, Subcommand};

use ot_engine_gpu::runtime;
use ot_engine_gpu::topk::bench::{self, BenchConfig, BenchPoint};
use ot_engine_gpu::{CudaDevice, DeviceSelection, VisibleDevices};
use serde_json::json;

/// `ot-engine client ...`: tools that drive the GPU directly, for measurement sessions.
#[derive(Debug, Subcommand)]
pub enum ClientCommand {
    /// Time the top-k kernels at a grid of shapes and write JSON (M1 row E9).
    TopkBench(TopkBenchArgs),
}

/// Arguments of `client topk-bench`; the defaults are the S10 grid.
#[derive(Debug, Args)]
pub struct TopkBenchArgs {
    /// Query rows per call.
    #[arg(long = "q", value_delimiter = ',', default_values_t = [1_usize, 8, 32])]
    qs: Vec<usize>,
    /// Profiles (columns) per row.
    #[arg(long = "n", value_delimiter = ',', default_values_t = [1_000_usize, 10_000, 100_000])]
    ns: Vec<usize>,
    /// Results per row.
    #[arg(long = "k", value_delimiter = ',', default_values_t = [1_usize, 2, 8])]
    ks: Vec<usize>,
    /// Untimed calls per shape before timing.
    #[arg(long, default_value_t = 20)]
    warmup: usize,
    /// Timed rounds; each round times every shape once.
    #[arg(long, default_value_t = 200)]
    rounds: usize,
    /// The CUDA ordinal among the visible devices.
    #[arg(long, default_value_t = 0)]
    ordinal: u32,
    /// Write the JSON here instead of stdout.
    #[arg(long)]
    out: Option<PathBuf>,
}

impl TopkBenchArgs {
    fn config(&self) -> BenchConfig {
        BenchConfig {
            qs: self.qs.clone(),
            ns: self.ns.clone(),
            ks: self.ks.clone(),
            warmup: self.warmup,
            rounds: self.rounds,
        }
    }
}

fn point_json(point: &BenchPoint) -> serde_json::Value {
    json!({
        "q": point.q,
        "n": point.n,
        "k": point.k,
        "samples": point.samples,
        "launch_p50_ms": point.launch.p50_ms,
        "launch_p95_ms": point.launch.p95_ms,
        "select_p50_ms": point.select.p50_ms,
        "select_p95_ms": point.select.p95_ms,
        "d2h_bytes_per_select": point.d2h_bytes_per_select,
    })
}

fn topk_bench(args: &TopkBenchArgs) -> Result<String, String> {
    let selection = DeviceSelection {
        ordinal: args.ordinal,
        declared_host_index: None,
        refuse_host_zero: true,
    };
    let selected = selection
        .resolve(&VisibleDevices::from_env())
        .map_err(|e| e.to_string())?;
    let runtime = Arc::new(
        runtime::open(&selected, runtime::Options::default())
            .map_err(|error| format!("opening the GPU: {error}"))?,
    );
    let device = Arc::new(CudaDevice::open(&selected).map_err(|e| e.to_string())?);
    let config = args.config();
    let executor = tokio::runtime::Builder::new_current_thread()
        .build()
        .map_err(|e| format!("cannot start the runtime: {e}"))?;
    let points = executor
        .block_on(bench::run(&runtime, &device, &config))
        .map_err(|error| error.to_string())?;
    let report = json!({
        "schema": "ot-topk-bench/v1",
        "device": runtime.device().name(),
        "capability": runtime.compute_capability().to_string(),
        "ptx_tier": runtime.ptx_tier().to_string(),
        "warmup": config.warmup,
        "rounds": config.rounds,
        "method": "CUDA events around both kernels; host clock around select; alternating order; nearest-rank percentiles",
        "points": points.iter().map(point_json).collect::<Vec<_>>(),
    });
    serde_json::to_string_pretty(&report).map_err(|error| error.to_string())
}

/// Runs a `client` subcommand; prints errors and returns the exit code.
pub fn run(command: &ClientCommand) -> ExitCode {
    let ClientCommand::TopkBench(args) = command;
    let result = topk_bench(args).and_then(|json| match &args.out {
        Some(path) => {
            std::fs::write(path, json + "\n").map_err(|e| format!("{}: {e}", path.display()))
        }
        None => {
            println!("{json}");
            Ok(())
        }
    });
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("ot-engine client topk-bench: {message}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use clap::Parser;

    use super::ClientCommand;

    #[derive(Debug, Parser)]
    struct Cli {
        #[command(subcommand)]
        command: ClientCommand,
    }

    fn parse(args: &[&str]) -> Result<super::TopkBenchArgs, clap::Error> {
        let cli = Cli::try_parse_from(std::iter::once("client").chain(args.iter().copied()))?;
        let ClientCommand::TopkBench(args) = cli.command;
        Ok(args)
    }

    #[test]
    fn defaults_are_the_s10_grid_and_flags_override_them() {
        let config = parse(&["topk-bench"]).unwrap().config();
        assert_eq!(config.qs, [1, 8, 32]);
        assert_eq!(config.ns, [1_000, 10_000, 100_000]);
        assert_eq!(config.ks, [1, 2, 8]);
        let args = parse(&["topk-bench", "--k", "2,4", "--out", "x.json"]).unwrap();
        assert_eq!(args.config().ks, [2, 4]);
        assert_eq!(args.out.as_deref(), Some(std::path::Path::new("x.json")));
        assert!(parse(&["topk-bench", "--k"]).is_err());
        assert!(parse(&["other"]).is_err());
        assert_eq!(parse(&["topk-bench"]).unwrap().ordinal, 0);
    }
}
