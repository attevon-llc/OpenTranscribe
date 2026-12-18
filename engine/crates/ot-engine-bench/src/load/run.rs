//! One run of a mix: the batch side over gRPC and the live side over WebSocket, at the same
//! time, for a window.
//!
//! The live sessions are `ot-live-sim`'s ([`crate::sim`]): the same plan, pacer and client, with a
//! `LagSink` on the log. Each session plays at most `window - stagger` seconds, so all of them
//! end inside the window.

use std::path::Path;
use std::time::Duration;

use super::arrivals::Order;
use super::batch::{BatchTarget, Plan as BatchPlan, Timing, drive};
use super::corpus::{self, Loaded, Recording, Skipped};
use super::lag::LagSink;
use super::mix::{LiveSpec, LoadMix};
use super::summary::{BatchReport, LiveReport, LoadReport};
use crate::client::RunClock;
use crate::schedule::{Meeting, Plan as LivePlan, SessionPlan};
use crate::sim::{Minter, Options, play_plan};

/// How a run is played.
#[derive(Debug, Clone, Copy)]
pub struct RunOptions {
    /// Seconds of load.
    pub window: Duration,
    /// How long in-flight batch jobs get after the window.
    pub grace: Duration,
    /// Live frame length, milliseconds.
    pub frame_ms: u32,
}

/// The live side's endpoint.
#[derive(Debug)]
pub struct LiveEndpoint {
    /// Where sessions get their URL and token.
    pub minter: Minter,
}

/// Every corpus of a mix, read.
#[derive(Debug, Default)]
pub(crate) struct Corpora {
    /// The batch side's recordings, every corpus together.
    pub batch: Vec<Recording>,
    /// The recordings of each live spec, in spec order.
    pub live: Vec<Vec<Recording>>,
    /// Optional manifests that are not there.
    pub skipped: Vec<Skipped>,
}

/// Loads every corpus of the mix.
///
/// # Errors
///
/// A message naming a corpus that cannot be read.
pub(crate) fn recordings(mix: &LoadMix, base: &Path) -> Result<Corpora, String> {
    let (mut batch, mut skipped) = (Vec::new(), Vec::new());
    if let Some(spec) = &mix.batch {
        for corpus in &spec.corpora {
            match corpus::load(corpus, base)? {
                Loaded::Recordings(r) => batch.extend(r),
                Loaded::Skipped(s) => skipped.push(s),
            }
        }
        if batch.is_empty() {
            return Err("every batch corpus was skipped: there is nothing to submit".into());
        }
    }
    let mut live = Vec::new();
    for spec in &mix.live {
        match corpus::load(&spec.corpus, base)? {
            Loaded::Recordings(r) => live.push(r),
            Loaded::Skipped(s) => {
                return Err(format!("live corpus {} is not present", s.manifest));
            }
        }
    }
    Ok(Corpora {
        batch,
        live,
        skipped,
    })
}

/// The sessions of every live spec as one plan; session indices are unique across specs.
///
/// # Errors
///
/// A message when a corpus has no lengths (a live stream needs WAV audio) or a spec cannot be
/// planned.
pub(crate) fn live_plan(mix: &LoadMix, corpora: &[Vec<Recording>]) -> Result<LivePlan, String> {
    let mut sessions: Vec<SessionPlan> = Vec::new();
    for (i, (spec, recordings)) in mix.live.iter().zip(corpora).enumerate() {
        let meetings = meetings(spec, recordings)?;
        let seed = mix.seed.wrapping_add(i as u64);
        let part = LivePlan::from_seed(
            seed,
            &meetings,
            spec.sessions as usize,
            spec.stagger_s,
            &[spec.engine.as_str()],
        )
        .map_err(|e| e.to_string())?;
        let offset = sessions.len();
        sessions.extend(part.sessions.into_iter().map(|mut s| {
            s.index += offset;
            s
        }));
    }
    Ok(LivePlan {
        seed: mix.seed,
        sessions,
    })
}

fn meetings(spec: &LiveSpec, recordings: &[Recording]) -> Result<Vec<Meeting>, String> {
    recordings
        .iter()
        .map(|r| {
            r.duration_s
                .map(|duration_s| Meeting {
                    recording_id: r.id.clone(),
                    audio: r.path.clone(),
                    duration_s,
                })
                .ok_or_else(|| {
                    format!(
                        "live engine `{}`: {} has no length in its manifest",
                        spec.engine, r.id
                    )
                })
        })
        .collect()
}

/// Plays `mix` against `batch` and `live` for the window.
///
/// # Errors
///
/// A message when the mix cannot be loaded or planned, a side has no endpoint, or the stagger of
/// a live spec leaves no time to play.
pub async fn run<T: BatchTarget>(
    mix: &LoadMix,
    base: &Path,
    batch: Option<&T>,
    live: Option<&LiveEndpoint>,
    opts: RunOptions,
) -> Result<LoadReport, String> {
    let corpora = recordings(mix, base)?;
    let window = opts.window.as_secs_f64();
    let batch_plan = match (&mix.batch, batch) {
        (Some(spec), Some(_)) => Some(BatchPlan {
            seed: mix.seed,
            arrival: spec.arrival.clone(),
            order: Order::new(mix.seed, &corpora.batch).ok_or("no batch recordings")?,
        }),
        (Some(_), None) => {
            return Err("the mix has a batch side and no engine gRPC endpoint".into());
        }
        (None, _) => None,
    };
    let live_run = match (mix.live.is_empty(), live) {
        (false, Some(endpoint)) => {
            let longest = mix.live.iter().map(|l| l.stagger_s).fold(0.0, f64::max);
            if longest >= window {
                return Err(format!(
                    "a live stagger of {longest} s leaves nothing to play in a {window} s window"
                ));
            }
            Some((live_plan(mix, &corpora.live)?, endpoint, window - longest))
        }
        (false, None) => return Err("the mix has a live side and no live endpoint".into()),
        (true, _) => None,
    };
    let timing = Timing {
        window: opts.window,
        grace: opts.grace,
    };
    let sink = LagSink::new();
    let batch_side = async {
        Ok::<_, String>(match (&batch_plan, batch) {
            (Some(plan), Some(target)) => Some(drive(target, plan, timing).await),
            _ => None,
        })
    };
    let live_side = async {
        match &live_run {
            Some((plan, endpoint, seconds)) => {
                let options = Options {
                    frame_ms: opts.frame_ms,
                    max_seconds: Some(*seconds),
                };
                let sessions = u32::try_from(plan.sessions.len()).unwrap_or(u32::MAX);
                let result = play_plan(
                    plan.clone(),
                    &endpoint.minter,
                    options,
                    RunClock::now(),
                    vec![Box::new(sink.clone())],
                )
                .await;
                // A run stopped at the session cap is not the mix asked for: it ends the load
                // run (the batch side too) instead of becoming a smaller report.
                let failed = match result {
                    Ok(()) => Vec::new(),
                    Err(e) if e.capped.is_some() => return Err(e.to_string()),
                    Err(e) => e.sessions,
                };
                Ok(Some((sessions, failed)))
            }
            None => Ok(None),
        }
    };
    let (stats, live_result) = tokio::try_join!(batch_side, live_side)?;
    let mut report = LoadReport::new(mix, window);
    report.skipped_corpora = corpora.skipped;
    if let (Some(spec), Some(stats)) = (&mix.batch, stats) {
        report.batch = Some(BatchReport::new(spec.arrival.clone(), timing, &stats));
    }
    if let Some((sessions, failed)) = live_result {
        report.live = Some(LiveReport::new(sessions, failed, sink.lag().summary()));
    }
    Ok(report)
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use super::*;

    fn g5() -> (LoadMix, PathBuf) {
        let dir =
            Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../docs/results/benchmark-corpus");
        (
            LoadMix::from_file(&dir.join("load_mix_g5.json")).unwrap(),
            dir,
        )
    }

    #[test]
    fn the_shipped_g5_mix_plans_forty_four_live_sessions_the_same_way_every_time() {
        let (mix, dir) = g5();
        let c = recordings(&mix, &dir).unwrap();
        assert_eq!((c.batch.len(), c.live.len(), c.skipped.len()), (16, 3, 0));
        let plan = live_plan(&mix, &c.live).unwrap();
        assert_eq!(plan, live_plan(&mix, &c.live).unwrap());
        let indices: Vec<usize> = plan.sessions.iter().map(|s| s.index).collect();
        assert_eq!(indices, (0..44).collect::<Vec<_>>());
        let count = |engine: &str| plan.sessions.iter().filter(|s| s.engine == engine).count();
        assert_eq!(
            (
                count("nvidia_streaming"),
                count("parakeet"),
                count("whisper")
            ),
            (32, 8, 4)
        );
        // 32 sessions over 16 meetings: every meeting twice, the second copy 300 s in.
        let streaming: Vec<_> = plan
            .sessions
            .iter()
            .filter(|s| {
                s.engine == "nvidia_streaming" && s.recording_id == plan.sessions[0].recording_id
            })
            .collect();
        assert_eq!(streaming.len(), 2);
    }

    #[test]
    fn a_live_corpus_without_lengths_is_refused() {
        let recordings = vec![Recording {
            id: "v1".into(),
            path: PathBuf::from("/v/v1.mp4"),
            file_name: "v1.mp4".into(),
            duration_s: None,
        }];
        let (mix, _) = g5();
        let err = live_plan(&mix, &[recordings]).unwrap_err();
        assert!(err.contains("v1 has no length"), "{err}");
    }
}
