//! The four S2 measurement modes over a loaded scriptrs pipeline. Each returns the `metrics`
//! object of the result envelope; word hypotheses are written for the parity scorers.

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

use anyhow::{Context, Result, bail};
use scriptrs::{
    LongFormConfig, LongFormTranscriptionPipeline, SchedulerConfig, TranscriptionScheduler,
};
use serde_json::{Value, json};
use spike_asr_common::audio::{SAMPLE_RATE, load_wav};
use spike_asr_common::hyp::Hyp;
use spike_asr_common::stats::summarize;
use spike_asr_common::vram::free_bytes;
use spike_asr_common::words::snap::{DEFAULT_TOLERANCE_S, snap_to_speech_edges};

use crate::inputs::Recording;
use crate::parakeet::words;

/// A recording held in memory.
pub struct Loaded {
    /// Recording id.
    pub id: String,
    /// Mono 16 kHz samples, shared with scheduler submissions.
    pub samples: Arc<[f32]>,
    /// File SHA-256.
    pub sha256: String,
}

impl Loaded {
    /// Duration in seconds.
    #[must_use]
    pub fn duration_s(&self) -> f64 {
        self.samples.len() as f64 / f64::from(SAMPLE_RATE)
    }
}

/// Decodes every recording up front so timings exclude disk and decode.
///
/// # Errors
/// Unreadable or non-16 kHz-mono file.
pub fn load_all(recs: &[Recording]) -> Result<Vec<Loaded>> {
    recs.iter()
        .map(|r| {
            let audio = load_wav(&r.path)?;
            Ok(Loaded {
                id: r.id.clone(),
                sha256: audio.sha256,
                samples: Arc::from(audio.samples),
            })
        })
        .collect()
}

/// Speech edges per recording id, as `{"ES2004a": [[start, end], ...]}` (S1's segmentation).
pub type SpeechEdges = BTreeMap<String, Vec<(f64, f64)>>;

/// Output location and labelling shared by the modes.
pub struct Sink<'a> {
    /// Directory receiving `<system>/<id>.json` hypotheses.
    pub out_dir: &'a Path,
    /// System label, e.g. `spike-parakeet-v2`.
    pub system: &'a str,
    /// `system_meta` of every hypothesis.
    pub meta: &'a Value,
}

/// Mode `long-form`: one file at a time through the long-form pipeline (S2 long-form leg and
/// the snap variant). With `edges`, a second hypothesis set `<system>-snap` is written.
///
/// # Errors
/// Transcription or I/O failure.
pub fn long_form(
    pipeline: &LongFormTranscriptionPipeline,
    config: &LongFormConfig,
    files: &[Loaded],
    sink: &Sink<'_>,
    edges: Option<&SpeechEdges>,
) -> Result<Value> {
    let mut per_file = Vec::new();
    let (mut audio_total, mut wall_total) = (0.0, 0.0);
    let mut snapped = (0usize, 0usize, 0usize);
    for file in files {
        let started = Instant::now();
        let result = pipeline
            .run_with_config(&file.samples, config)
            .with_context(|| format!("transcribing {}", file.id))?;
        let wall = started.elapsed().as_secs_f64();
        let mut hyp_words = words(&result.tokens);
        let hyp = Hyp::asr_only(
            &file.id,
            sink.system,
            sink.meta.clone(),
            &file.sha256,
            file.duration_s(),
            hyp_words.clone(),
        );
        hyp.write_into(&sink.out_dir.join(sink.system))?;
        if let Some(speech) = edges.and_then(|e| e.get(&file.id)) {
            let stats = snap_to_speech_edges(&mut hyp_words, speech, DEFAULT_TOLERANCE_S);
            snapped = (
                snapped.0 + stats.words,
                snapped.1 + stats.starts_snapped,
                snapped.2 + stats.ends_snapped,
            );
            let snap_system = format!("{}-snap", sink.system);
            Hyp::asr_only(
                &file.id,
                &snap_system,
                sink.meta.clone(),
                &file.sha256,
                file.duration_s(),
                hyp_words,
            )
            .write_into(&sink.out_dir.join(&snap_system))?;
        }
        audio_total += file.duration_s();
        wall_total += wall;
        per_file.push(json!({
            "id": file.id, "audio_s": file.duration_s(), "wall_s": wall,
            "rtfx": file.duration_s() / wall, "words": result.tokens.len(),
        }));
    }
    Ok(json!({
        "mode": "long-form",
        "files": per_file,
        "audio_s": audio_total, "wall_s": wall_total, "rtfx": audio_total / wall_total,
        "snap": edges.map(|_| json!({
            "tolerance_s": DEFAULT_TOLERANCE_S, "words": snapped.0,
            "starts_snapped": snapped.1, "ends_snapped": snapped.2,
        })),
    }))
}

/// Mode `scheduler`: `clients` closed-loop submitters over `rounds` passes of the file list.
///
/// # Errors
/// Scheduler failure.
pub fn scheduler_run(
    scheduler: &TranscriptionScheduler,
    files: &[Loaded],
    clients: usize,
    rounds: usize,
) -> Result<Value> {
    let total = files.len() * rounds;
    let next = AtomicUsize::new(0);
    let started = Instant::now();
    let latencies: Vec<Result<Vec<f64>>> = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..clients)
            .map(|_| {
                scope.spawn(|| -> Result<Vec<f64>> {
                    let mut mine = Vec::new();
                    loop {
                        let i = next.fetch_add(1, Ordering::Relaxed);
                        if i >= total {
                            return Ok(mine);
                        }
                        let file = &files[i % files.len()];
                        let t = Instant::now();
                        scheduler.transcribe(Arc::clone(&file.samples))?;
                        mine.push(t.elapsed().as_secs_f64() * 1e3);
                    }
                })
            })
            .collect();
        handles
            .into_iter()
            .map(|h| h.join().unwrap_or_else(|_| bail!("client thread panicked")))
            .collect()
    });
    let mut all = Vec::new();
    for client in latencies {
        all.extend(client?);
    }
    let wall = started.elapsed().as_secs_f64();
    let audio: f64 = (0..total)
        .map(|i| files[i % files.len()].duration_s())
        .sum();
    Ok(json!({
        "clients": clients, "requests": total, "audio_s": audio, "wall_s": wall,
        "rtfx": audio / wall, "latency_ms": summarize(&all),
    }))
}

/// Mode `cache-growth`: free VRAM before load, after load and after a sweep over clip shapes
/// and concurrent batch sizes (D6a: the half-of-free cache and its growth).
///
/// # Errors
/// NVML or scheduler failure.
pub fn cache_growth(
    physical_gpu: u32,
    free_before_load: u64,
    scheduler: &TranscriptionScheduler,
    source: &Loaded,
) -> Result<Value> {
    let free_after_load = free_bytes(physical_gpu)?;
    let rate = SAMPLE_RATE as usize;
    let mut series = Vec::new();
    for seconds in [1usize, 2, 3, 5, 8, 12, 20, 30, 38] {
        let clip = clip_at(&source.samples, 60, seconds)?;
        for _ in 0..2 {
            scheduler.transcribe(Arc::clone(&clip))?;
        }
        series.push(
            json!({"shape": format!("clip_{seconds}s"), "samples": seconds * rate,
            "free_bytes": free_bytes(physical_gpu)?}),
        );
    }
    for batch in [1usize, 4, 16, 32] {
        let clip = clip_at(&source.samples, 120, 10)?;
        let pending: Result<Vec<_>, _> = (0..batch)
            .map(|_| scheduler.submit(Arc::clone(&clip)))
            .collect();
        for p in pending? {
            p.wait()?;
        }
        series.push(json!({"shape": format!("concurrent_{batch}x10s"), "free_bytes": free_bytes(physical_gpu)?}));
    }
    let free_after_sweep = free_bytes(physical_gpu)?;
    Ok(json!({
        "mode": "cache-growth",
        "free_before_load": free_before_load, "free_after_load": free_after_load,
        "free_after_sweep": free_after_sweep,
        "load_cost_bytes": free_before_load.saturating_sub(free_after_load),
        "growth_during_sweep_bytes": free_after_load.saturating_sub(free_after_sweep),
        "shapes": series,
    }))
}

fn clip_at(samples: &Arc<[f32]>, from_s: usize, len_s: usize) -> Result<Arc<[f32]>> {
    let rate = SAMPLE_RATE as usize;
    let start = from_s * rate;
    let end = start + len_s * rate;
    match samples.get(start..end) {
        Some(slice) => Ok(Arc::from(slice)),
        None => bail!("recording too short for a {len_s}s clip at {from_s}s"),
    }
}

/// Mode `fairness`: clip latency alone versus behind a long file submitted first (L2-A slices).
///
/// # Errors
/// Scheduler failure or a recording too short for the clips.
pub fn fairness(
    scheduler: &TranscriptionScheduler,
    big: &Loaded,
    clip_source: &Loaded,
    clips: usize,
) -> Result<Value> {
    let clip_set: Vec<Arc<[f32]>> = (0..clips)
        .map(|i| clip_at(&clip_source.samples, 30 + i * 35, 30))
        .collect::<Result<_>>()?;
    let alone = clip_latencies(scheduler, &clip_set)?;
    let big_started = Instant::now();
    let big_pending = scheduler.submit(Arc::clone(&big.samples))?;
    std::thread::sleep(Duration::from_secs(1));
    let behind = clip_latencies(scheduler, &clip_set)?;
    big_pending.wait()?;
    let (a, b) = (summarize(&alone), summarize(&behind));
    Ok(json!({
        "mode": "fairness", "big_id": big.id, "big_audio_s": big.duration_s(),
        "big_wall_s": big_started.elapsed().as_secs_f64(), "clips": clips,
        "clip_latency_ms_alone": a, "clip_latency_ms_behind_big": b,
        "p95_ratio": a.as_ref().zip(b.as_ref()).map(|(a, b)| b.p95 / a.p95),
    }))
}

fn clip_latencies(scheduler: &TranscriptionScheduler, clips: &[Arc<[f32]>]) -> Result<Vec<f64>> {
    clips
        .iter()
        .map(|clip| {
            let t = Instant::now();
            scheduler.transcribe(Arc::clone(clip))?;
            let latency_ms = t.elapsed().as_secs_f64() * 1e3;
            std::thread::sleep(Duration::from_millis(200));
            Ok(latency_ms)
        })
        .collect()
}

/// Scheduler settings from the CLI overrides, defaults elsewhere.
#[must_use]
pub fn scheduler_config(
    decoder_rows: Option<usize>,
    max_batch: Option<usize>,
    min_batch: Option<usize>,
    frames_per_batch: Option<usize>,
) -> SchedulerConfig {
    let d = SchedulerConfig::default();
    SchedulerConfig {
        decoder_rows: decoder_rows.unwrap_or(d.decoder_rows),
        max_batch: max_batch.unwrap_or(d.max_batch),
        min_batch: min_batch.unwrap_or(d.min_batch),
        frames_per_batch: frames_per_batch.unwrap_or(d.frames_per_batch),
        ..d
    }
}
