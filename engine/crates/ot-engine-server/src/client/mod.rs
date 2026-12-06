//! `ot-engine client`: measurement and smoke commands that run next to an engine.
//!
//! `capacity`, `diarize` and `embed` call a running engine over gRPC (`diar`); `topk-bench`
//! drives the GPU directly and needs the `kernels` feature (`topk`). One subcommand tree.

mod diar;
#[cfg(feature = "kernels")]
mod topk;

use std::io::Write;
use std::process::ExitCode;

use clap::Subcommand;

/// `ot-engine client <command>`.
#[derive(Debug, Subcommand)]
pub(crate) enum ClientCommand {
    /// Print `AdminService.Capacity`.
    Capacity(diar::Connection),
    /// Diarize a recording through a diarization-only job and time it.
    Diarize(diar::DiarizeArgs),
    /// Embed windows and write the vectors.
    Embed(diar::EmbedArgs),
    /// Time the top-k kernels at a grid of shapes and write JSON (M1 row E9; feature `kernels`).
    #[cfg(feature = "kernels")]
    TopkBench(topk::TopkBenchArgs),
}

/// Runs a client command; prints its JSON, or the error on stderr.
pub(crate) fn run(cmd: &ClientCommand) -> ExitCode {
    #[cfg(feature = "kernels")]
    if let ClientCommand::TopkBench(args) = cmd {
        return topk::run(args);
    }
    let rt = match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    {
        Ok(rt) => rt,
        Err(e) => return fail(&format!("cannot start the runtime: {e}")),
    };
    let result = rt.block_on(async {
        match cmd {
            ClientCommand::Capacity(c) => diar::capacity(c).await,
            ClientCommand::Diarize(a) => diar::diarize(a).await,
            ClientCommand::Embed(a) => diar::embed(a).await,
            #[cfg(feature = "kernels")]
            ClientCommand::TopkBench(_) => Err("unreachable: topk-bench returned above".into()),
        }
    });
    match result {
        Ok(v) => {
            let _ = writeln!(std::io::stdout(), "{v:#}");
            ExitCode::SUCCESS
        }
        Err(e) => fail(&e),
    }
}

fn fail(message: &str) -> ExitCode {
    let _ = writeln!(std::io::stderr(), "{message}");
    ExitCode::FAILURE
}
