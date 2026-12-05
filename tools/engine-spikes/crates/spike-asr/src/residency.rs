//! S7 engines held resident together: load order, VRAM after every load, a bounded mixed run
//! and repeated load/evict cycles of the evictable (CT2 Whisper) family.

use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::Duration;

use anyhow::{Context, Result, anyhow, bail};
use clap::ValueEnum;
use scriptrs::{
    LongFormTranscriptionPipeline, SchedulerConfig, StreamingModel, TranscriptionScheduler,
};
use serde_json::{Value, json};
use speakrs::{ExecutionMode, OwnedDiarizationPipeline};
use spike_asr_common::mel::log_mel;
use spike_asr_common::vram::free_bytes;

use crate::parakeet::{self, ModelArg, PrecisionArg};
use crate::stream::{load_model, run_streams};
use crate::whisper_ct2::{ComputeArg, Ct2Whisper, DeviceArg};

/// An engine of the co-residency set.
#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum)]
pub enum Kind {
    /// speakrs diarization.
    Speakrs,
    /// Parakeet through the scriptrs scheduler (capped batch).
    Parakeet,
    /// Whisper through CT2.
    Whisper,
    /// Nemotron streaming with N open streams.
    Nemotron,
}

/// Where each engine's weights live and how it is configured.
pub struct Paths<'a> {
    /// speakrs models dir.
    pub speakrs: Option<&'a Path>,
    /// Parakeet native dir and checkpoint.
    pub parakeet: Option<(&'a Path, ModelArg)>,
    /// Scheduler `max_batch` cap for Parakeet.
    pub parakeet_max_batch: usize,
    /// CT2 Whisper dir.
    pub whisper: Option<&'a Path>,
    /// Nemotron dir and stream count.
    pub nemotron: Option<(&'a Path, usize)>,
}

/// A loaded engine.
pub enum Engine {
    /// speakrs pipeline.
    Speakrs(Box<OwnedDiarizationPipeline>),
    /// Parakeet scheduler.
    Parakeet(TranscriptionScheduler),
    /// CT2 Whisper.
    Whisper(Box<Ct2Whisper>),
    /// Nemotron model and its stream count.
    Nemotron(StreamingModel, usize),
}

fn need<T>(value: Option<T>, what: &str) -> Result<T> {
    value.ok_or_else(|| anyhow!("--{what} is required for this engine"))
}

/// Loads one engine.
///
/// # Errors
/// Missing path or a load failure.
pub fn load(kind: Kind, paths: &Paths<'_>) -> Result<Engine> {
    Ok(match kind {
        Kind::Speakrs => Engine::Speakrs(Box::new(
            OwnedDiarizationPipeline::from_dir(
                need(paths.speakrs, "speakrs-dir")?,
                ExecutionMode::Cuda,
            )
            .map_err(|e| anyhow!(e.to_string()))?,
        )),
        Kind::Parakeet => {
            let (dir, model) = need(paths.parakeet, "parakeet-dir")?;
            let cfg = SchedulerConfig {
                max_batch: paths.parakeet_max_batch,
                decoder_rows: paths
                    .parakeet_max_batch
                    .max(SchedulerConfig::DEFAULT_DECODER_ROWS),
                min_batch: paths
                    .parakeet_max_batch
                    .min(SchedulerConfig::DEFAULT_MIN_BATCH),
                ..SchedulerConfig::default()
            };
            let bundle = parakeet::bundle(dir, model, PrecisionArg::Fp16);
            Engine::Parakeet(
                LongFormTranscriptionPipeline::from_bundle(bundle)?.into_scheduler(cfg)?,
            )
        }
        Kind::Whisper => Engine::Whisper(Box::new(Ct2Whisper::load(
            need(paths.whisper, "whisper-dir")?,
            DeviceArg::Cuda,
            ComputeArg::Int8Float16,
        )?)),
        Kind::Nemotron => {
            let (dir, streams) = need(paths.nemotron, "nemotron-dir")?;
            Engine::Nemotron(load_model(dir, 160, streams, PrecisionArg::Fp16)?, streams)
        }
    })
}

/// Runs the engine once on `audio` so its allocator and caches take their working size.
///
/// # Errors
/// Engine failure.
pub fn touch(engine: &mut Engine, audio: &Arc<[f32]>) -> Result<()> {
    match engine {
        Engine::Speakrs(p) => {
            p.run(&audio[..audio.len().min(60 * 16_000)])
                .map_err(|e| anyhow!(e.to_string()))?;
        }
        Engine::Parakeet(s) => {
            s.transcribe(Arc::clone(audio))?;
        }
        Engine::Whisper(w) => {
            let mel = log_mel(&audio[..audio.len().min(30 * 16_000)], w.n_mels())
                .context("short audio")?;
            w.generate_burst(&mel.window(0), 8, "en")?;
        }
        Engine::Nemotron(m, streams) => {
            run_streams(m, std::slice::from_ref(audio), *streams, 5.0, false)?;
        }
    }
    Ok(())
}

/// Free VRAM after loading and touching each engine in `order`.
///
/// # Errors
/// Load, touch or NVML failure.
pub fn load_in_order(
    gpu: u32,
    order: &[Kind],
    paths: &Paths<'_>,
    audio: &Arc<[f32]>,
) -> Result<(Vec<Engine>, Value)> {
    let start = free_bytes(gpu)?;
    let (mut engines, mut rows) = (Vec::new(), Vec::new());
    for kind in order {
        let mut engine = load(*kind, paths)?;
        let after_load = free_bytes(gpu)?;
        touch(&mut engine, audio)?;
        let after_touch = free_bytes(gpu)?;
        rows.push(
            json!({"engine": format!("{kind:?}"), "free_after_load": after_load,
            "free_after_touch": after_touch, "cumulative_used": start.saturating_sub(after_touch)}),
        );
        engines.push(engine);
    }
    Ok((engines, json!({"free_at_start": start, "steps": rows})))
}

/// Runs every engine in its own thread for `duration`; returns iterations per engine.
///
/// # Errors
/// The first engine failure.
pub fn mixed_run(engines: Vec<Engine>, audio: &Arc<[f32]>, duration: Duration) -> Result<Value> {
    let stop = AtomicBool::new(false);
    let counts: Vec<(String, AtomicU64)> = engines
        .iter()
        .map(|e| (engine_name(e).to_owned(), AtomicU64::new(0)))
        .collect();
    std::thread::scope(|scope| {
        let handles: Vec<_> = engines
            .into_iter()
            .zip(&counts)
            .map(|(mut engine, (_, n))| {
                let stop = &stop;
                scope.spawn(move || -> Result<()> {
                    while !stop.load(Ordering::Acquire) {
                        touch(&mut engine, audio)?;
                        n.fetch_add(1, Ordering::Relaxed);
                    }
                    Ok(())
                })
            })
            .collect();
        std::thread::sleep(duration);
        stop.store(true, Ordering::Release);
        for h in handles {
            h.join().map_err(|_| anyhow!("engine thread panicked"))??;
        }
        Ok::<(), anyhow::Error>(())
    })?;
    Ok(json!(
        counts
            .iter()
            .map(|(name, n)| (name.clone(), n.load(Ordering::Relaxed)))
            .collect::<std::collections::BTreeMap<_, _>>()
    ))
}

fn engine_name(e: &Engine) -> &'static str {
    match e {
        Engine::Speakrs(_) => "speakrs",
        Engine::Parakeet(_) => "parakeet",
        Engine::Whisper(_) => "whisper",
        Engine::Nemotron(..) => "nemotron",
    }
}

/// `cycles` times: drop the Whisper engine, reload it and touch it; free VRAM after each tenth
/// cycle and the last. Growth across cycles is the leak signal.
///
/// # Errors
/// Load, touch or NVML failure.
pub fn evict_cycles(
    gpu: u32,
    cycles: usize,
    paths: &Paths<'_>,
    audio: &Arc<[f32]>,
) -> Result<Value> {
    if cycles == 0 {
        bail!("cycles must be positive");
    }
    let mut series = Vec::new();
    for i in 1..=cycles {
        let mut engine = load(Kind::Whisper, paths)?;
        touch(&mut engine, audio)?;
        drop(engine);
        if i % 10 == 0 || i == cycles || i == 1 {
            series.push(json!({"cycle": i, "free_after_evict": free_bytes(gpu)?}));
        }
    }
    Ok(json!({"cycles": cycles, "series": series}))
}
