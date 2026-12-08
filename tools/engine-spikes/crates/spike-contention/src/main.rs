//! Spike X (plan 6.2): does stream priority or a host turn gate fix live-against-batch contention?
//!
//! Stream A loops heavy kernels; stream B runs a chain of small kernels plus one host read every
//! period. Modes: `alone` (B only), `default`, `priority` (B at the greatest priority, A at the
//! least), `gate` (host mutex: A per batch, B per whole chain). Prints one JSON line per cell,
//! then the decision line. `--dry-run` swaps the GPU for sleeps and needs no card.
//!
//! GPU run: `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=<n> spike-contention --out FILE`
//! (never GPU 0, enforced). About 13 minutes with the defaults.

use std::fs::File;
use std::io::Write;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use anyhow::Result;
use clap::Parser;
use serde_json::{Value, json};
use spike_common::SpikeError;
use spike_common::gpu::GpuTarget;
use spike_contention::cuda::Device;
use spike_contention::fake::FakeRig;
use spike_contention::harness::{Outcome, Rig, RunCfg, run};
use spike_contention::{
    DECISION_HEAVY_MS, Decision, Latency, Mode, RULE_TEXT, decide, parse_modes, plan_cells,
};

#[derive(Parser)]
#[command(about = "Spike X: stream priority vs a host turn gate for live-against-batch contention")]
struct Cli {
    /// Modes to run, comma separated.
    #[arg(long, default_value = "alone,default,priority,gate")]
    modes: String,
    /// Heavy (A) kernel durations in ms, comma separated.
    #[arg(long, value_delimiter = ',', default_value = "2,10,50")]
    heavy_ms: Vec<u32>,
    /// Chains timed per cell.
    #[arg(long, default_value_t = 500)]
    chains: usize,
    /// Milliseconds between chain starts.
    #[arg(long, default_value_t = 160)]
    period_ms: u64,
    /// Small kernels in one B chain.
    #[arg(long, default_value_t = 500)]
    chain_kernels: u32,
    /// Heavy kernels per A batch (the unit the gate is taken for).
    #[arg(long, default_value_t = 4)]
    batch: u32,
    /// No GPU: sleeping stand-in rig, to check wiring and output.
    #[arg(long)]
    dry_run: bool,
    /// Also write the JSON lines here.
    #[arg(long)]
    out: Option<PathBuf>,
}

fn line(mode: Mode, heavy_ms: Option<u32>, cli: &Cli, out: &Outcome, iters: Option<u32>) -> Value {
    let kps = out.heavy_kernels as f64 / out.elapsed_s;
    json!({
        "spike": "contention",
        "mode": mode.name(),
        "heavy_ms": heavy_ms,
        "b_chain_ms": Latency::of(&out.chain_ms),
        "a_kernels_per_s": mode.runs_heavy().then_some(kps),
        "a_ideal_kernels_per_s": heavy_ms.map(|ms| 1000.0 / f64::from(ms)),
        "a_iters": iters,
        "chain_kernels": cli.chain_kernels,
        "period_ms": cli.period_ms,
        "batch": cli.batch,
    })
}

fn p95_of(lines: &[Value], mode: &str, heavy_ms: Option<u32>) -> Option<f64> {
    lines
        .iter()
        .find(|l| l["mode"] == mode && l["heavy_ms"] == json!(heavy_ms))?
        .pointer("/b_chain_ms/p95")?
        .as_f64()
}

fn execute(cli: &Cli) -> Result<Vec<Value>> {
    let modes = parse_modes(&cli.modes).map_err(SpikeError::Invalid)?;
    let device = if cli.dry_run {
        None
    } else {
        GpuTarget::from_process_env()?;
        Some(Device::open()?)
    };
    let mut sink = cli.out.as_ref().map(File::create).transpose()?;
    let mut lines = Vec::new();
    for (mode, heavy_ms) in plan_cells(&modes, &cli.heavy_ms) {
        let cfg = RunCfg {
            chains: cli.chains,
            period: Duration::from_millis(cli.period_ms),
            heavy: mode.runs_heavy(),
            gate: mode.gated(),
        };
        let size = heavy_ms.unwrap_or(0);
        let (outcome, iters) = match &device {
            Some(d) => {
                let rig = d.rig(mode, size, cli.batch, cli.chain_kernels)?;
                (
                    run(&rig as &dyn Rig, cfg)?,
                    mode.runs_heavy().then(|| rig.iters()),
                )
            }
            None => {
                let rig = FakeRig {
                    heavy_ms: size,
                    batch: cli.batch,
                };
                (run(&rig, cfg)?, None)
            }
        };
        let value = line(mode, heavy_ms, cli, &outcome, iters);
        println!("{value}");
        if let Some(f) = sink.as_mut() {
            writeln!(f, "{value}")?;
        }
        lines.push(value);
    }
    Ok(lines)
}

fn finish(cli: &Cli, lines: &[Value]) -> Result<()> {
    let alone = p95_of(lines, "alone", None);
    let priority = p95_of(lines, "priority", Some(DECISION_HEAVY_MS));
    let decision = decide(alone, priority);
    let value = json!({
        "spike": "contention",
        "decision": decision,
        "alone_p95_ms": alone,
        "priority_p95_ms_at_10ms": priority,
        "ratio": alone.zip(priority).map(|(a, p)| p / a),
        "rule": RULE_TEXT,
        "dry_run": cli.dry_run,
    });
    println!("{value}");
    println!("RULE: {RULE_TEXT}");
    println!(
        "DECISION: {}",
        match decision {
            Decision::G2 => "build G2 (stream priority) first",
            Decision::G1 => "build G1 (turn gate)",
            Decision::Undetermined => "undetermined (need alone and priority at 10 ms)",
        }
    );
    if let Some(path) = &cli.out {
        let mut f = std::fs::OpenOptions::new().append(true).open(path)?;
        writeln!(f, "{value}")?;
    }
    Ok(())
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    match execute(&cli).and_then(|lines| finish(&cli, &lines)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("spike-contention: {e}");
            ExitCode::FAILURE
        }
    }
}
