//! S6b: live re-decode on unmodified engines. Each session replays audio in real time; every hop
//! the growing buffer is re-decoded by the offline engine, words are committed by LocalAgreement-2
//! and an utterance is finalised after 600 ms of quiet (an energy-gate endpointer stands in for
//! Silero VAD, see `spike_asr_common::endpoint`).
//!
//! Subcommands: `parakeet` (320 ms hop, sessions 1, 4, 8 through the scriptrs scheduler) and
//! `whisper` (1 s hop, sessions 1 and 4 through ct2rs; needs the `ct2` feature). Result `metrics`:
//! `runs[]` of `{engine, hop_ms, sessions, partial_latency_ms, final_latency_ms,
//! gpu_duty_per_session, gpu_duty_total, ...}`. Hypotheses go to `--out-dir/<system>-s<k>/` (the
//! committed words) and `<system>-offline-s<k>/` (the offline transcript of the same clip), with
//! absolute times and `system_meta.region` = the clip's span in the recording: score each against
//! the reference restricted to that region.
//!
//! Run with `CUDA_VISIBLE_DEVICES=<n>` (never GPU 0).

use std::path::PathBuf;

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use scriptrs::{LongFormTranscriptionPipeline, SchedulerConfig};
use serde_json::{Value, json};
use spike_asr::inputs::{InputArgs, write_json};
use spike_asr::live::{ParakeetDecoder, Replayed, replay, summarise};
use spike_asr::parakeet::{self, ModelArg, PrecisionArg, SCRIPTRS_VERSION};
use spike_asr::parakeet_modes::load_all;
use spike_asr_common::hyp::Hyp;
use spike_asr_common::redecode::{SessionParams, to_hyp_words};
use spike_asr_common::result::SpikeResult;
use spike_asr_common::run::GpuRun;

#[derive(Parser)]
#[command(about = "S6b: live re-decode prototype (LocalAgreement-2, 600 ms endpointing)")]
struct Cli {
    /// Hypothesis output directory.
    #[arg(long)]
    out_dir: PathBuf,
    /// Seconds of audio per session.
    #[arg(long, default_value_t = 120.0)]
    seconds: f64,
    /// Seconds between session start offsets in the source recording.
    #[arg(long, default_value_t = 150.0)]
    stride_s: f64,
    /// The `ot-spike-result/v1` file.
    #[arg(long)]
    result: PathBuf,
    #[command(flatten)]
    inputs: InputArgs,
    #[command(subcommand)]
    engine: Engine,
}

#[derive(Subcommand)]
enum Engine {
    /// Parakeet through the scriptrs scheduler.
    Parakeet {
        /// Native models directory.
        #[arg(long)]
        models_dir: PathBuf,
        /// Checkpoint.
        #[arg(long, value_enum, default_value = "v2")]
        model: ModelArg,
        /// Hop, ms.
        #[arg(long, default_value_t = 320)]
        hop_ms: u32,
        /// Session counts.
        #[arg(long, value_delimiter = ',', default_value = "1,4,8")]
        sessions: Vec<usize>,
    },
    /// Whisper through ct2rs.
    #[cfg(feature = "ct2")]
    Whisper {
        /// CT2 model directory.
        #[arg(long)]
        model_dir: PathBuf,
        /// Hop, ms.
        #[arg(long, default_value_t = 1000)]
        hop_ms: u32,
        /// Session counts.
        #[arg(long, value_delimiter = ',', default_value = "1,4")]
        sessions: Vec<usize>,
    },
}

fn params(hop_ms: u32, max_buffer_s: f64) -> SessionParams {
    SessionParams {
        hop_s: f64::from(hop_ms) / 1000.0,
        endpoint_silence_s: 0.6,
        endpoint_db: -45.0,
        max_buffer_s,
        paced: true,
    }
}

fn write_hyps(
    cli: &Cli,
    system: &str,
    id: &str,
    sha: &str,
    duration_s: f64,
    replayed: &[Replayed],
) -> Result<()> {
    for s in replayed {
        let region = json!([s.offset_s, s.offset_s + cli.seconds]);
        let shift =
            |words: Vec<spike_asr_common::hyp::HypWord>| -> Vec<spike_asr_common::hyp::HypWord> {
                words
                    .into_iter()
                    .map(|mut w| {
                        w.start = w.start.map(|t| t + s.offset_s);
                        w.end = w.end.map(|t| t + s.offset_s);
                        w
                    })
                    .collect()
            };
        let meta = json!({"region": region, "session": s.index});
        let live = shift(to_hyp_words(&s.output.committed));
        Hyp::asr_only(
            id,
            &format!("{system}-s{}", s.index),
            meta.clone(),
            sha,
            duration_s,
            live,
        )
        .write_into(&cli.out_dir.join(format!("{system}-s{}", s.index)))?;
        Hyp::asr_only(
            id,
            &format!("{system}-offline-s{}", s.index),
            meta,
            sha,
            duration_s,
            shift(s.offline.clone()),
        )
        .write_into(&cli.out_dir.join(format!("{system}-offline-s{}", s.index)))?;
    }
    Ok(())
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let run = GpuRun::begin()?;
    let files = load_all(&cli.inputs.recordings()?)?;
    let first = files.first().context("no input")?;
    let mut result = SpikeResult::new(
        "S6b",
        "spike-redecode",
        json!({"seconds": cli.seconds, "stride_s": cli.stride_s}),
    );
    result.pin("scriptrs", SCRIPTRS_VERSION);
    result.notes.push("endpointing: energy gate stand-in for Silero VAD (not exposed as a streaming API by scriptrs)".to_owned());
    let mut runs: Vec<Value> = Vec::new();
    match &cli.engine {
        Engine::Parakeet {
            models_dir,
            model,
            hop_ms,
            sessions,
        } => {
            let bundle = parakeet::bundle(models_dir, *model, PrecisionArg::Fp16);
            let scheduler = LongFormTranscriptionPipeline::from_bundle(bundle)?
                .into_scheduler(SchedulerConfig::default())?;
            for n in sessions {
                let replayed = replay(
                    &ParakeetDecoder(&scheduler),
                    &first.samples,
                    *n,
                    cli.seconds,
                    cli.stride_s,
                    &params(*hop_ms, 15.0),
                )
                .map_err(|e| anyhow::anyhow!(e.to_string()))?;
                write_hyps(
                    &cli,
                    &format!("spike-redecode-parakeet-n{n}"),
                    &first.id,
                    &first.sha256,
                    first.duration_s(),
                    &replayed,
                )?;
                runs.push(json!({"engine": "parakeet", "hop_ms": hop_ms, "summary": summarise(&replayed)}));
            }
        }
        #[cfg(feature = "ct2")]
        Engine::Whisper {
            model_dir,
            hop_ms,
            sessions,
        } => {
            use spike_asr::live::WhisperDecoder;
            use spike_asr::whisper_ct2::{ComputeArg, Ct2Whisper, DeviceArg};
            let ct2 = Ct2Whisper::load(model_dir, DeviceArg::Cuda, ComputeArg::Int8Float16)?;
            result.pin("ct2rs", spike_asr::whisper_ct2::CT2RS_VERSION);
            for n in sessions {
                let replayed = replay(
                    &WhisperDecoder(&ct2),
                    &first.samples,
                    *n,
                    cli.seconds,
                    cli.stride_s,
                    &params(*hop_ms, 25.0),
                )
                .map_err(|e| anyhow::anyhow!(e.to_string()))?;
                write_hyps(
                    &cli,
                    &format!("spike-redecode-whisper-n{n}"),
                    &first.id,
                    &first.sha256,
                    first.duration_s(),
                    &replayed,
                )?;
                runs.push(
                    json!({"engine": "whisper", "hop_ms": hop_ms, "summary": summarise(&replayed)}),
                );
            }
        }
    }
    result.metrics = json!({"runs": runs});
    run.finish(&mut result);
    write_json(&cli.result, &serde_json::to_value(&result)?)
}
