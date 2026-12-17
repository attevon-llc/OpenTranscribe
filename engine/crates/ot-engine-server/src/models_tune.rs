//! `ot-engine models tune --set diar`: write speakrs' CUDA tune file for this card.
//!
//! Exit codes: 0 done, 1 the tuner failed, 2 bad input (a set other than `diar`, a configuration
//! that does not load), 4 this build has no CUDA backend, 5 the card or the tune lock is busy.
//! `avencera/speakrs/docs/cuda.md` (Tuning: "Run tuning when other GPU work is stopped").

use std::io::Write;
use std::path::PathBuf;
use std::process::ExitCode;

use clap::Args;
use ot_engine_config::{LoadInputs, ProcessEnv, load_with};
use ot_engine_diar::Math;
use ot_engine_diar::tune::{self, CardGate, TuneError, TuneRequest};
use ot_engine_gpu::{CudaIdentity, DriverIdentity, NvmlLib, NvmlSource};
use ot_engine_server::asr::whisper_sizer;
use ot_engine_server::card_rules::card_facts_system;
use ot_engine_server::settings::need;

const EXIT_BAD_INPUT: u8 = 2;
const EXIT_NOT_CUDA: u8 = 4;
const EXIT_BUSY: u8 = 5;
const MIB: u64 = 1024 * 1024;

/// Arguments of `models tune`.
#[derive(Debug, Args)]
pub(crate) struct TuneArgs {
    /// The set to tune; only `diar` (speakrs) has a tuner.
    #[arg(long, default_value = "diar")]
    set: String,
    /// Operator file layered over the profile, as for `serve`.
    #[arg(long)]
    operator_file: Option<PathBuf>,
    /// Measure and print the table without writing the tune file.
    #[arg(long)]
    dry_run: bool,
    /// Refuse when the card already holds more than this many MiB (the driver's own context and
    /// a desktop's share are below it; a serving engine is far above).
    #[arg(long, default_value_t = 768)]
    max_used_mib: u64,
}

/// NVML says nothing but this process is on the card.
struct NvmlIdle {
    max_used: u64,
}

impl CardGate for NvmlIdle {
    fn check_idle(&self) -> Result<(), TuneError> {
        let busy = |why: String| TuneError::Busy(why);
        let nvml = NvmlLib::load()
            .map_err(|e| busy(format!("NVML failed: {e}")))?
            .ok_or_else(|| busy("NVML is absent, so the card cannot be checked".into()))?;
        let card = DriverIdentity
            .card(0)
            .map_err(|e| busy(format!("the card cannot be read: {e}")))?;
        let used = nvml
            .reading(&card.uuid, std::process::id())
            .map_err(|e| busy(format!("NVML failed: {e}")))?
            .used_bytes;
        if used > self.max_used {
            return Err(busy(format!(
                "the card already holds {} MiB (limit {} MiB); stop the engine and other GPU work first",
                used / MIB,
                self.max_used / MIB
            )));
        }
        Ok(())
    }
}

fn request(args: &TuneArgs) -> Result<TuneRequest, String> {
    let gpu = card_facts_system(0).map_err(|e| format!("cannot read the card: {e}"))?;
    let loaded = load_with(
        &LoadInputs {
            operator_file: args.operator_file.as_deref(),
            env: &ProcessEnv,
            gpu,
        },
        whisper_sizer(),
    )
    .map_err(|e| e.to_string())?;
    let m = &loaded.config.models.speakrs_community1;
    let math = |v| match v {
        ot_engine_config::MathMode::Fp32 => Math::Fp32,
        ot_engine_config::MathMode::Tf32 => Math::Tf32,
    };
    let key = "models.speakrs-community1";
    Ok(TuneRequest {
        model_dir: PathBuf::from(&m.dir),
        output: PathBuf::from(&m.tune_file),
        device: 0,
        dry_run: args.dry_run,
        segmentation_math: math(m.segmentation_math),
        embedding_math: math(need(&format!("{key}.embedding_math"), &m.embedding_math)?),
    })
}

/// Runs `models tune`.
pub(crate) fn run(args: &TuneArgs, out: &mut dyn Write) -> ExitCode {
    let fail = |code: u8, why: &dyn std::fmt::Display| {
        let _ = writeln!(std::io::stderr(), "{why}");
        ExitCode::from(code)
    };
    if args.set != "diar" {
        return fail(
            EXIT_BAD_INPUT,
            &format!("no tuner for set `{}`; only `diar` has one", args.set),
        );
    }
    let tuner = match tune::speakrs_tuner() {
        Ok(t) => t,
        Err(e) => return fail(EXIT_NOT_CUDA, &e),
    };
    let req = match request(args) {
        Ok(r) => r,
        Err(e) => return fail(EXIT_BAD_INPUT, &e),
    };
    let gate = NvmlIdle {
        max_used: args.max_used_mib * MIB,
    };
    match tune::run(tuner.as_ref(), &gate, &req, out) {
        Ok(report) => {
            let _ = writeln!(
                out,
                "{} {}",
                if report.written {
                    "wrote"
                } else {
                    "would write"
                },
                report.path.display()
            );
            ExitCode::SUCCESS
        }
        Err(e @ TuneError::Busy(_)) => fail(EXIT_BUSY, &e),
        Err(e @ TuneError::NotBuiltForCuda) => fail(EXIT_NOT_CUDA, &e),
        Err(e) => fail(1, &e),
    }
}
