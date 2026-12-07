//! The matcher's one OS thread: it takes the sessions' ticks off a bounded queue, groups them
//! by index, and answers each group with a single lookup.
//!
//! Model-adjacent work never runs on a tokio worker (Wave 4 plan §3.7), so a session hands its
//! centroids over and returns at once. The queue is bounded; a tick that finds it full is
//! dropped and counted, which is safe because a centroid is a running sum and the next tick
//! carries a newer one. The thread ends when every sender is gone.

use std::sync::Arc;
use std::sync::mpsc::{Receiver, SyncSender, sync_channel};
use std::time::Instant;

use ot_engine_core::metrics::EngineMetrics;

use super::index::UnitQuery;
use super::matcher::Observation;
use super::session::SessionCore;
use super::store::IndexEntry;
use crate::clock::SessionTime;
use crate::parts::SpeakerCentroid;
use crate::protocol::VoiceprintState;

/// Ticks waiting for the thread.
const QUEUE: usize = 256;
/// Ticks taken in one pass (one lookup per index covers them all).
const PASS: usize = 64;

/// One session's centroids at one moment.
#[derive(Debug)]
pub(super) struct Tick {
    pub(super) core: Arc<SessionCore>,
    pub(super) at: SessionTime,
    pub(super) speakers: Vec<SpeakerCentroid>,
}

/// Starts the thread; the returned sender is how sessions reach it.
///
/// # Errors
///
/// When the operating system refuses a thread.
pub(super) fn spawn(metrics: Arc<EngineMetrics>) -> std::io::Result<SyncSender<Tick>> {
    let (tx, rx) = sync_channel(QUEUE);
    std::thread::Builder::new()
        .name("voiceprint-matcher".to_owned())
        .spawn(move || run(&rx, &metrics))?;
    Ok(tx)
}

fn run(rx: &Receiver<Tick>, metrics: &EngineMetrics) {
    while let Ok(first) = rx.recv() {
        let mut pass = vec![first];
        pass.extend(rx.try_iter().take(PASS - 1));
        let mut groups: Vec<(Arc<IndexEntry>, Vec<&Tick>)> = Vec::new();
        for tick in &pass {
            let Some(entry) = tick.core.entry() else {
                continue;
            };
            match groups.iter_mut().find(|(e, _)| Arc::ptr_eq(e, &entry)) {
                Some((_, ticks)) => ticks.push(tick),
                None => groups.push((entry, vec![tick])),
            }
        }
        for (entry, ticks) in &groups {
            answer(entry, ticks, metrics);
        }
    }
}

/// One lookup for every speaker of every tick of one index; the results are applied while the
/// index is still read-locked.
fn answer(entry: &IndexEntry, ticks: &[&Tick], metrics: &EngineMetrics) {
    let index = entry.read();
    if entry.status().state != VoiceprintState::Ready {
        return;
    }
    let mut queries = Vec::new();
    let mut owners = Vec::new();
    for tick in ticks {
        for centroid in &tick.speakers {
            match UnitQuery::from_sum(&centroid.sum) {
                Ok(q) => {
                    queries.push(q);
                    owners.push((*tick, centroid));
                }
                Err(e) => {
                    tracing::debug!(speaker = centroid.speaker, error = %e, "centroid not matched")
                }
            }
        }
    }
    let began = Instant::now();
    let tops = index.lookup(&queries);
    metrics
        .live
        .voiceprint_lookup_seconds
        .observe(began.elapsed().as_secs_f64());
    let bands = index.bands();
    for ((tick, centroid), top) in owners.into_iter().zip(tops) {
        let obs = Observation {
            top,
            evidence_s: centroid.evidence_s,
        };
        tick.core.apply(tick.at, centroid.speaker, &bands, &obs);
    }
}
