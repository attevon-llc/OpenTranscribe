//! scriptrs `StreamingModel` driver for S6: N concurrent streams fed one chunk per round, with
//! per-round latency (the whole push-and-process round is every chunk's latency, as in
//! scriptrs' own `stream_bench`) and optional background load for the contention runs.

use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use anyhow::{Context, Result, bail};
use scriptrs::{Stream, StreamingConfig, StreamingModel};
use spike_asr_common::audio::SAMPLE_RATE;
use spike_asr_common::stats::{Summary, summarize};

use crate::parakeet::PrecisionArg;

/// Encoder frames of lookahead for a chunk length on the English Nemotron model (80 ms frames,
/// a chunk spans `1 + lookahead` frames).
///
/// # Errors
/// Chunk lengths the model was not trained with.
pub fn lookahead_for_chunk_ms(chunk_ms: u32) -> Result<usize> {
    match chunk_ms {
        80 => Ok(0),
        160 => Ok(1),
        560 => Ok(6),
        1120 => Ok(13),
        other => bail!("chunk {other} ms is not one of 80, 160, 560, 1120"),
    }
}

/// Loads the English Nemotron streaming model for `streams` open streams.
///
/// # Errors
/// Missing weights or a CUDA failure.
pub fn load_model(
    dir: &Path,
    chunk_ms: u32,
    streams: usize,
    precision: PrecisionArg,
) -> Result<StreamingModel> {
    let config = StreamingConfig {
        max_streams: streams,
        max_batch: streams,
        precision: precision.precision(),
        ..StreamingConfig::new(lookahead_for_chunk_ms(chunk_ms)?)
    };
    StreamingModel::from_native_dir(dir, &config).with_context(|| dir.display().to_string())
}

/// Result of one stream run.
#[derive(Debug, serde::Serialize)]
pub struct StreamRun {
    /// Streams run.
    pub streams: usize,
    /// Chunk length, ms.
    pub chunk_ms: f64,
    /// Latency of a round (every chunk in it), ms, warm-up excluded.
    pub chunk_latency_ms: Option<Summary>,
    /// Audio seconds processed over wall seconds, summed over streams.
    pub aggregate_rt: f64,
    /// Rounds that took longer than the chunk period (paced runs only matter).
    pub overruns: usize,
    /// Rounds measured.
    pub rounds: usize,
}

/// Runs `streams` streams over `sources` (stream `i` reads `sources[i % len]`, offset by
/// `i * 37 s`, wrapping) for `seconds` of audio per stream. `paced` waits out the chunk period
/// each round, the real-time condition the live budget refers to.
///
/// # Errors
/// scriptrs failure or empty sources.
pub fn run_streams(
    model: &StreamingModel,
    sources: &[Arc<[f32]>],
    streams: usize,
    seconds: f64,
    paced: bool,
) -> Result<StreamRun> {
    if sources.iter().all(|s| s.is_empty()) {
        bail!("no audio to stream");
    }
    let chunk = model.chunk_samples();
    let period = Duration::from_secs_f64(chunk as f64 / f64::from(SAMPLE_RATE));
    let mut open: Vec<Stream> = (0..streams)
        .map(|_| model.open_stream())
        .collect::<Result<_, _>>()?;
    let mut cursors: Vec<usize> = (0..streams)
        .map(|i| (i * 37 * SAMPLE_RATE as usize) % sources[i % sources.len()].len().max(1))
        .collect();
    let total_rounds = (seconds / period.as_secs_f64()).ceil() as usize;
    let warmup = 10.min(total_rounds / 4);
    let (mut latencies, mut overruns) = (Vec::new(), 0usize);
    let started = Instant::now();
    for round in 0..total_rounds {
        let tick = Instant::now();
        for (i, stream) in open.iter_mut().enumerate() {
            let src = &sources[i % sources.len()];
            let mut piece = Vec::with_capacity(chunk);
            while piece.len() < chunk {
                let take = (chunk - piece.len()).min(src.len() - cursors[i]);
                piece.extend_from_slice(&src[cursors[i]..cursors[i] + take]);
                cursors[i] = (cursors[i] + take) % src.len();
            }
            stream.push(&piece)?;
        }
        let mut refs: Vec<&mut Stream> = open.iter_mut().collect();
        model.process(&mut refs)?;
        let took = tick.elapsed();
        if round >= warmup {
            latencies.push(took.as_secs_f64() * 1e3);
            overruns += usize::from(took > period);
        }
        if paced && let Some(rest) = period.checked_sub(took) {
            std::thread::sleep(rest);
        }
    }
    let wall = started.elapsed().as_secs_f64();
    Ok(StreamRun {
        streams,
        chunk_ms: period.as_secs_f64() * 1e3,
        rounds: latencies.len(),
        chunk_latency_ms: summarize(&latencies),
        aggregate_rt: (total_rounds * streams) as f64 * period.as_secs_f64() / wall,
        overruns,
    })
}

/// Runs `measured` while `load` loops on another thread until `measured` returns; returns the
/// measurement and how many loop iterations the load completed.
///
/// # Errors
/// The first failure of either side.
pub fn with_background<T>(
    load: impl Fn(&AtomicBool) -> Result<u64> + Sync,
    measured: impl FnOnce() -> Result<T>,
) -> Result<(T, u64)> {
    let stop = AtomicBool::new(false);
    std::thread::scope(|scope| {
        let handle = scope.spawn(|| load(&stop));
        let out = measured();
        stop.store(true, Ordering::Release);
        let iterations = handle
            .join()
            .map_err(|_| anyhow::anyhow!("load thread panicked"))??;
        Ok((out?, iterations))
    })
}

/// Loop body for Parakeet saturation: `clients` threads transcribing `clip` back to back.
///
/// # Errors
/// Scheduler failure.
pub fn saturate_scheduler(
    scheduler: &scriptrs::TranscriptionScheduler,
    clip: &Arc<[f32]>,
    clients: usize,
    stop: &AtomicBool,
) -> Result<u64> {
    let total = std::sync::atomic::AtomicU64::new(0);
    std::thread::scope(|scope| {
        let handles: Vec<_> = (0..clients)
            .map(|_| {
                scope.spawn(|| -> Result<()> {
                    while !stop.load(Ordering::Acquire) {
                        scheduler.transcribe(Arc::clone(clip))?;
                        total.fetch_add(1, Ordering::Relaxed);
                    }
                    Ok(())
                })
            })
            .collect();
        for h in handles {
            h.join().map_err(|_| anyhow::anyhow!("client panicked"))??;
        }
        Ok::<(), anyhow::Error>(())
    })?;
    Ok(total.load(Ordering::Relaxed))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chunk_lengths_map_to_the_trained_lookaheads() {
        assert_eq!(lookahead_for_chunk_ms(160).unwrap(), 1);
        assert_eq!(lookahead_for_chunk_ms(560).unwrap(), 6);
        assert!(lookahead_for_chunk_ms(100).is_err());
    }

    #[test]
    fn background_load_runs_until_the_measurement_ends() {
        let (value, iterations) = with_background(
            |stop| {
                let mut n = 0;
                while !stop.load(Ordering::Acquire) {
                    n += 1;
                    std::thread::sleep(Duration::from_millis(1));
                }
                Ok(n)
            },
            || {
                std::thread::sleep(Duration::from_millis(30));
                Ok(7)
            },
        )
        .unwrap();
        assert_eq!(value, 7);
        assert!(iterations >= 2, "load iterated {iterations} times");
    }

    #[test]
    fn a_failing_measurement_still_stops_the_load() {
        let result: Result<(u8, u64)> = with_background(
            |stop| {
                while !stop.load(Ordering::Acquire) {
                    std::thread::sleep(Duration::from_millis(1));
                }
                Ok(0)
            },
            || bail!("measure failed"),
        );
        assert!(result.is_err());
    }
}
