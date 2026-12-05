//! Drives `EmbeddingModel::embed_batch` through a dynamic batcher fed by a seeded Poisson
//! arrival process (compiled only with a CUDA feature).
//!
//! The generator thread releases requests at their scheduled instants whether or not the worker
//! has kept up (open loop), so overload shows as queue time instead of being hidden by slowing
//! the sender. The channel is bounded at the cell's request count, so the sender never blocks.

use std::collections::VecDeque;
use std::sync::mpsc::{self, RecvTimeoutError, TryRecvError};
use std::time::{Duration, Instant};

use speakrs::inference::{EmbeddingModel, MaskedEmbeddingInput};
use spike_common::{Result, SpikeError};

use crate::batching::{Action, Policy, next_action, poisson_arrivals};

/// Window length the embedding model takes, in samples (10 s at 16 kHz).
const WINDOW_SAMPLES: usize = 160_000;

/// Frames of the segmentation mask grid the embedding model expects.
const MASK_FRAMES: usize = 589;

/// Distinct 10 s windows (cycled by request index) with an all-ones speaker mask.
#[derive(Debug)]
pub struct Inputs {
    windows: Vec<Vec<f32>>,
    mask: Vec<f32>,
}

impl Inputs {
    /// Cut up to `count` consecutive 10 s windows out of `audio`.
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::Invalid`] when `audio` is shorter than one window.
    pub fn from_audio(audio: &[f32], count: usize) -> Result<Self> {
        let (chunks, _tail) = audio.as_chunks::<WINDOW_SAMPLES>();
        let windows: Vec<Vec<f32>> = chunks
            .iter()
            .take(count.max(1))
            .map(|chunk| chunk.to_vec())
            .collect();
        if windows.is_empty() {
            return Err(SpikeError::Invalid(
                "audio is shorter than one 10 s window".into(),
            ));
        }
        Ok(Self {
            windows,
            mask: vec![1.0; MASK_FRAMES],
        })
    }

    fn batch(&self, first: usize, size: usize) -> Vec<MaskedEmbeddingInput<'_>> {
        (0..size)
            .map(|i| MaskedEmbeddingInput {
                audio: &self.windows[(first + i) % self.windows.len()],
                mask: &self.mask,
                clean_mask: None,
            })
            .collect()
    }
}

fn embed(model: &mut EmbeddingModel, batch: &[MaskedEmbeddingInput<'_>]) -> Result<Duration> {
    let started = Instant::now();
    model
        .embed_batch(batch)
        .map_err(|e| SpikeError::engine("embed_batch", e))?;
    Ok(started.elapsed())
}

/// Back-to-back throughput at one batch size, in windows per second: 5 warm-up batches, then
/// `iterations` timed ones.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] on an inference failure.
pub fn solo_throughput(
    model: &mut EmbeddingModel,
    inputs: &Inputs,
    batch: usize,
    iterations: usize,
) -> Result<f64> {
    for step in 0..5 {
        embed(model, &inputs.batch(step * batch, batch))?;
    }
    let mut busy = Duration::ZERO;
    for step in 0..iterations {
        busy += embed(model, &inputs.batch(step * batch, batch))?;
    }
    Ok((iterations * batch) as f64 / busy.as_secs_f64())
}

/// What one cell measured.
#[derive(Debug)]
pub struct CellRun {
    /// First scheduled arrival to last completion, seconds.
    pub wall_s: f64,
    /// Per request: time from its arrival to the start of its batch, milliseconds.
    pub queue_ms: Vec<f64>,
    /// Per request: the compute time of its batch, milliseconds.
    pub compute_ms: Vec<f64>,
    /// Size of every launched batch.
    pub batch_sizes: Vec<usize>,
}

/// Run one cell: `requests` Poisson arrivals at `rate_per_s` through a batcher with `policy`.
///
/// # Errors
///
/// Returns [`SpikeError::Engine`] on an inference failure.
pub fn run_cell(
    model: &mut EmbeddingModel,
    inputs: &Inputs,
    rate_per_s: f64,
    requests: usize,
    policy: Policy,
    seed: u64,
) -> Result<CellRun> {
    let offsets = poisson_arrivals(rate_per_s, requests, seed);
    let (sender, receiver) = mpsc::sync_channel::<Instant>(requests.max(1));
    let origin = Instant::now() + Duration::from_millis(50);
    std::thread::scope(|scope| {
        scope.spawn(move || {
            for offset in offsets {
                let due = origin + offset;
                std::thread::sleep(due.saturating_duration_since(Instant::now()));
                if sender.send(due).is_err() {
                    return;
                }
            }
        });
        serve(model, inputs, &receiver, policy, origin)
    })
}

fn serve(
    model: &mut EmbeddingModel,
    inputs: &Inputs,
    receiver: &mpsc::Receiver<Instant>,
    policy: Policy,
    origin: Instant,
) -> Result<CellRun> {
    let mut queue: VecDeque<Instant> = VecDeque::new();
    let mut run = CellRun {
        wall_s: 0.0,
        queue_ms: Vec::new(),
        compute_ms: Vec::new(),
        batch_sizes: Vec::new(),
    };
    let mut closed = false;
    let mut served = 0_usize;
    loop {
        loop {
            match receiver.try_recv() {
                Ok(arrival) => queue.push_back(arrival),
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    closed = true;
                    break;
                }
            }
        }
        let oldest_wait = queue
            .front()
            .map(|t| Instant::now().saturating_duration_since(*t));
        let action = match next_action(queue.len(), oldest_wait, policy) {
            // the sender is gone: nothing more will arrive, so do not wait for company
            Action::Wait(_) if closed => Action::Launch(queue.len()),
            other => other,
        };
        match action {
            Action::Idle if closed => break,
            Action::Idle => match receiver.recv() {
                Ok(arrival) => queue.push_back(arrival),
                Err(_) => closed = true,
            },
            Action::Wait(delay) => match receiver.recv_timeout(delay) {
                Ok(arrival) => queue.push_back(arrival),
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => closed = true,
            },
            Action::Launch(size) => {
                let arrivals: Vec<Instant> = queue.drain(..size).collect();
                let started = Instant::now();
                let compute = embed(model, &inputs.batch(served, size))?;
                served += size;
                run.queue_ms.extend(
                    arrivals
                        .iter()
                        .map(|a| started.saturating_duration_since(*a).as_secs_f64() * 1e3),
                );
                run.compute_ms
                    .extend(std::iter::repeat_n(compute.as_secs_f64() * 1e3, size));
                run.batch_sizes.push(size);
            }
        }
    }
    run.wall_s = origin.elapsed().as_secs_f64();
    Ok(run)
}
