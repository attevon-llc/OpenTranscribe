//! Which audio each simulated session plays, when it starts and on which engine.
//!
//! The plan is a pure function of the seed and the meeting list: a run can be repeated, and two
//! runs of the same seed are comparable. The only randomness is a keyed hash (SHA-256 of the seed,
//! the session index and a label) used to order the meetings and spread the start times, so no
//! generator state exists to drift between versions of a crate.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

/// Seconds into a meeting the second copy of it starts.
pub(crate) const COPY_OFFSET_S: f64 = 300.0;

/// One recording a session can play.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Meeting {
    /// Recording id (`EN2002a`).
    pub recording_id: String,
    /// WAV path.
    pub audio: PathBuf,
    /// Length in seconds.
    pub duration_s: f64,
}

/// One session of the plan.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionPlan {
    /// Position in the plan; also the session id in the run log.
    pub index: usize,
    /// The meeting played.
    pub recording_id: String,
    /// Its WAV file.
    pub audio: PathBuf,
    /// 0 for the first time the meeting is played in the plan, 1 for the second, and so on.
    pub copy: usize,
    /// Where in the recording the stream starts, seconds.
    pub audio_offset_s: f64,
    /// Wall-clock delay before the session connects, seconds, inside `[0, stagger_s)`.
    pub start_delay_s: f64,
    /// Engine requested in `start` (`auto`, `nvidia_streaming`, `parakeet`, `whisper`).
    pub engine: String,
}

/// A whole run's sessions.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Plan {
    /// The seed the plan came from.
    pub seed: u64,
    /// The sessions, in index order.
    pub sessions: Vec<SessionPlan>,
}

/// Why a plan could not be made.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum PlanError {
    /// There is nothing to play.
    #[error("the meeting list is empty")]
    NoMeetings,
    /// No engine was named.
    #[error("the engine list is empty")]
    NoEngines,
}

/// A stable 64-bit draw for `(seed, index, label)`.
pub(crate) fn draw(seed: u64, index: usize, label: &str) -> u64 {
    let mut h = Sha256::new();
    h.update(seed.to_le_bytes());
    h.update((index as u64).to_le_bytes());
    h.update(label.as_bytes());
    let d = h.finalize();
    u64::from_le_bytes([d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7]])
}

impl Plan {
    /// `n_sessions` sessions over `meetings`, in a seed-dependent order, each meeting played
    /// `n / m` times (the remainder by the first meetings of the order) with copy `k` starting
    /// `k * 300 s` into the recording, connects spread over `stagger_s`, engines cycled.
    ///
    /// # Errors
    ///
    /// [`PlanError`] for an empty meeting or engine list.
    pub fn from_seed(
        seed: u64,
        meetings: &[Meeting],
        n_sessions: usize,
        stagger_s: f64,
        engines: &[&str],
    ) -> Result<Self, PlanError> {
        if meetings.is_empty() {
            return Err(PlanError::NoMeetings);
        }
        if engines.is_empty() {
            return Err(PlanError::NoEngines);
        }
        let mut order: Vec<&Meeting> = meetings.iter().collect();
        order.sort_by_key(|m| (draw(seed, 0, &m.recording_id), m.recording_id.clone()));
        let sessions = (0..n_sessions)
            .map(|index| {
                let meeting = order[index % order.len()];
                let copy = index / order.len();
                let jitter = (draw(seed, index, "start") >> 11) as f64 / (1_u64 << 53) as f64;
                SessionPlan {
                    index,
                    recording_id: meeting.recording_id.clone(),
                    audio: meeting.audio.clone(),
                    copy,
                    audio_offset_s: copy as f64 * COPY_OFFSET_S,
                    start_delay_s: jitter * stagger_s,
                    engine: engines[index % engines.len()].to_owned(),
                }
            })
            .collect();
        Ok(Self { seed, sessions })
    }
}

/// The meetings of a corpus manifest (`docs/results/benchmark-corpus/parity_ami_test16.json`), audio under
/// `audio_root`.
///
/// # Errors
///
/// A message naming the unreadable or malformed file.
pub fn load_meetings(manifest: &Path, audio_root: &Path) -> Result<Vec<Meeting>, String> {
    #[derive(Deserialize)]
    struct File {
        recording_id: String,
        filename: String,
        duration_s: f64,
    }
    #[derive(Deserialize)]
    struct Manifest {
        files: Vec<File>,
    }
    let text = std::fs::read_to_string(manifest)
        .map_err(|e| format!("reading {}: {e}", manifest.display()))?;
    let parsed: Manifest =
        serde_json::from_str(&text).map_err(|e| format!("{}: {e}", manifest.display()))?;
    Ok(parsed
        .files
        .into_iter()
        .map(|f| Meeting {
            recording_id: f.recording_id,
            audio: audio_root.join(f.filename),
            duration_s: f.duration_s,
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn meetings(n: usize) -> Vec<Meeting> {
        (0..n)
            .map(|i| Meeting {
                recording_id: format!("M{i:02}"),
                audio: PathBuf::from(format!("/a/M{i:02}.wav")),
                duration_s: 2000.0,
            })
            .collect()
    }

    #[test]
    fn the_same_seed_gives_the_same_plan_and_another_seed_a_different_one() {
        let m = meetings(16);
        let a = Plan::from_seed(7, &m, 32, 60.0, &["auto"]).unwrap();
        assert_eq!(a, Plan::from_seed(7, &m, 32, 60.0, &["auto"]).unwrap());
        assert_ne!(a, Plan::from_seed(8, &m, 32, 60.0, &["auto"]).unwrap());
    }

    #[test]
    fn thirty_two_sessions_play_every_meeting_twice_the_second_copy_300_s_in() {
        let m = meetings(16);
        let plan = Plan::from_seed(1, &m, 32, 60.0, &["auto"]).unwrap();
        for meeting in &m {
            let mine: Vec<&SessionPlan> = plan
                .sessions
                .iter()
                .filter(|s| s.recording_id == meeting.recording_id)
                .collect();
            assert_eq!(mine.len(), 2, "{}", meeting.recording_id);
            let offsets: Vec<f64> = mine.iter().map(|s| s.audio_offset_s).collect();
            assert_eq!(offsets, [0.0, COPY_OFFSET_S]);
        }
        assert!(
            plan.sessions
                .iter()
                .all(|s| (0.0..60.0).contains(&s.start_delay_s))
        );
    }

    #[test]
    fn engines_cycle_and_empty_inputs_are_refused() {
        let m = meetings(2);
        let plan = Plan::from_seed(1, &m, 4, 1.0, &["parakeet", "whisper"]).unwrap();
        let engines: Vec<&str> = plan.sessions.iter().map(|s| s.engine.as_str()).collect();
        assert_eq!(engines, ["parakeet", "whisper", "parakeet", "whisper"]);
        assert_eq!(
            Plan::from_seed(1, &[], 1, 1.0, &["auto"]),
            Err(PlanError::NoMeetings)
        );
        assert_eq!(
            Plan::from_seed(1, &m, 1, 1.0, &[]),
            Err(PlanError::NoEngines)
        );
    }

    #[test]
    fn the_shipped_corpus_manifest_loads_sixteen_meetings() {
        let path = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../docs/results/benchmark-corpus/parity_ami_test16.json");
        let meetings = load_meetings(&path, Path::new("/audio")).unwrap();
        assert_eq!(meetings.len(), 16);
        assert!(meetings[0].audio.starts_with("/audio/ami/audio"));
    }
}
