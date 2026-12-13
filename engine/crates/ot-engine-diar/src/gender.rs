//! Speaker gender from audio the engine already holds: the model interface and the policy that
//! decides which windows of a speaker it sees and how their answers become one verdict.
//!
//! The policy is the Python task's, and the Python task stays the golden oracle until it is
//! deleted (`speaker_attribute_task.py::_detect_speaker_attributes` for the window choice,
//! `speaker_attribute_inference.py::_run_gender_inference_parallel` and
//! `speaker_attribute_task.py::_store_gender_results` for the vote,
//! `speaker_attribute_service.py::center_crop` for the crop):
//!
//! 1. a speaker's spans are merged when the gap is at most [`MERGE_GAP_S`];
//! 2. the [`MAX_WINDOWS`] longest merged spans of at least [`MIN_SPAN_S`] are kept, longest first;
//! 3. each is cut to [`GenderPolicy::max_clip_seconds`] around its midpoint;
//! 4. a clip under [`MIN_SAMPLES`] samples is skipped, not classified;
//! 5. each clip votes for its most probable label with that probability, and the verdict is the
//!    label with the larger sum, its confidence that sum over the number of clips that voted.
//!
//! The model is behind [`GenderClassifier`]: the production type lives with the encoder code
//! (`ot-encoder`, family `wav2vec2`), tests use a scripted one. Nothing here loads a model, and
//! nothing runs one unless the request asked (the callers check the flag before calling in).

use std::sync::Arc;

use tokio_util::sync::CancellationToken;

use crate::error::DiarError;
use crate::types::Gender;

/// Samples per second of the audio the engine holds.
pub const SAMPLE_RATE: f64 = 16_000.0;
/// Labels in the model's output order (`config.id2label` of the pinned checkpoint).
pub const LABELS: [&str; 2] = ["female", "male"];
/// Spans of one speaker closer than this are one span (`merge_adjacent_segments`, seconds).
pub const MERGE_GAP_S: f64 = 0.5;
/// Shortest merged span worth classifying (`SPEAKER_SHORT_SEGMENT_MIN_DURATION`, seconds).
pub const MIN_SPAN_S: f64 = 0.5;
/// Most windows that vote for one speaker.
pub const MAX_WINDOWS: usize = 5;
/// A clip with fewer samples than this is too short to vote.
pub const MIN_SAMPLES: usize = 16_000;
/// Longest clip the model sees, seconds (`DEFAULT_MAX_CLIP_SECONDS`).
pub const DEFAULT_MAX_CLIP_SECONDS: f64 = 20.0;
/// The least `max_clip_seconds` the Python setting accepts.
pub const MIN_MAX_CLIP_SECONDS: f64 = 2.0;

/// The model's softmax output, in [`LABELS`] order.
pub type Probabilities = [f32; 2];

/// Why gender could not be classified.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum GenderError {
    /// The policy was given a value it cannot use.
    #[error("gender policy: {0}")]
    Config(String),
    /// The model failed on one clip; the next clip may succeed.
    #[error("gender inference failed: {0}")]
    Inference(String),
    /// The device is unusable.
    #[error("gender device fault: {0}")]
    DeviceFault(String),
    /// The job was cancelled.
    #[error("cancelled")]
    Cancelled,
}

impl From<GenderError> for DiarError {
    fn from(e: GenderError) -> Self {
        match e {
            GenderError::Config(m) => Self::InvalidInput(m),
            GenderError::Inference(m) => Self::Inference(m),
            GenderError::DeviceFault(m) => Self::DeviceFault(m),
            GenderError::Cancelled => Self::Cancelled,
        }
    }
}

/// The gender model: one clip in, the probability of each label out.
///
/// What an implementation must do, because the Python path does it through `transformers`:
///
/// * the clip is 16 kHz mono `f32` in the decoder's range, between [`MIN_SAMPLES`] samples and
///   the policy's maximum; the implementation does **not** crop or pad it;
/// * it applies the checkpoint's feature extractor (`Wav2Vec2FeatureExtractor`, `do_normalize`):
///   subtract the clip's mean, divide by `sqrt(variance + 1e-7)`, over the whole clip;
/// * it returns the **softmax** of the two logits in [`LABELS`] order (`female`, `male`).
///
/// `classify` blocks; callers run it off the async runtime.
pub trait GenderClassifier: Send + Sync + 'static {
    /// The probability of each label for `clip`.
    ///
    /// # Errors
    ///
    /// [`GenderError::Inference`] when this clip fails (the policy skips it),
    /// [`GenderError::DeviceFault`] when nothing further can run.
    fn classify(&self, clip: &[f32]) -> Result<Probabilities, GenderError>;

    /// The probability of each label for every clip, in order; one result per clip, so a clip
    /// that fails is its own [`GenderError::Inference`] and the others still answer. A model that
    /// runs clips together overrides this; the default is [`Self::classify`] on each, stopping at
    /// a device fault or a cancel (the clips after it get that error without being run).
    fn classify_many(&self, clips: &[&[f32]]) -> Vec<Result<Probabilities, GenderError>> {
        let mut out: Vec<Result<Probabilities, GenderError>> = Vec::with_capacity(clips.len());
        for clip in clips {
            let answer = match out.last() {
                Some(Err(e @ (GenderError::DeviceFault(_) | GenderError::Cancelled))) => {
                    Err(e.clone())
                }
                _ => self.classify(clip),
            };
            out.push(answer);
        }
        out
    }
}

/// Clips sent to the model in one call: the encoder's largest pass.
const CLASSIFY_BATCH: usize = 16;

/// How much of a speaker the model sees.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct GenderPolicy {
    max_clip_seconds: f64,
}

impl GenderPolicy {
    /// A policy with a clip cap of `max_clip_seconds`.
    ///
    /// # Errors
    ///
    /// [`GenderError::Config`] when the cap is not finite or is below
    /// [`MIN_MAX_CLIP_SECONDS`] (the Python setting's floor).
    pub fn new(max_clip_seconds: f64) -> Result<Self, GenderError> {
        if !max_clip_seconds.is_finite() || max_clip_seconds < MIN_MAX_CLIP_SECONDS {
            return Err(GenderError::Config(format!(
                "max_clip_seconds must be at least {MIN_MAX_CLIP_SECONDS}, not {max_clip_seconds}"
            )));
        }
        Ok(Self { max_clip_seconds })
    }

    /// The longest clip the model sees, seconds.
    #[must_use]
    pub const fn max_clip_seconds(&self) -> f64 {
        self.max_clip_seconds
    }
}

impl Default for GenderPolicy {
    fn default() -> Self {
        Self {
            max_clip_seconds: DEFAULT_MAX_CLIP_SECONDS,
        }
    }
}

/// The windows of one speaker the model will see, in the order they vote, as `(start_s, end_s)`.
///
/// `spans` are the speaker's turns or segments, in any order. This is the Python task's chain of
/// `merge_adjacent_segments`, `select_top_segments` and `center_window`; spans that are not
/// finite or are empty are dropped, which Python never receives.
#[must_use]
pub fn select_windows(spans: &[(f64, f64)], policy: GenderPolicy) -> Vec<(f64, f64)> {
    let mut sorted: Vec<(f64, f64)> = spans
        .iter()
        .copied()
        .filter(|&(s, e)| s.is_finite() && e.is_finite() && e > s)
        .collect();
    // Stable, like Python's `sorted(key=start)`: equal starts keep their input order.
    sorted.sort_by(|a, b| a.0.total_cmp(&b.0));
    let mut merged: Vec<(f64, f64)> = Vec::new();
    for (start, end) in sorted {
        match merged.last_mut() {
            Some(prev) if start - prev.1 <= MERGE_GAP_S => prev.1 = prev.1.max(end),
            _ => merged.push((start, end)),
        }
    }
    // Stable and longest first, like `sorted(reverse=True)`: equal lengths keep time order.
    merged.sort_by(|a, b| (b.1 - b.0).total_cmp(&(a.1 - a.0)));
    merged
        .into_iter()
        .take(MAX_WINDOWS)
        .filter(|&(s, e)| e - s >= MIN_SPAN_S)
        .map(|(s, e)| center_window(s, e, policy.max_clip_seconds))
        .collect()
}

fn center_window(start: f64, end: f64, max_duration: f64) -> (f64, f64) {
    let duration = end - start;
    if duration <= max_duration {
        return (start, end);
    }
    let start = start + (duration - max_duration) / 2.0;
    (start, start + max_duration)
}

/// The verdict of a speaker from the answers of its clips, or `None` when no clip voted.
#[must_use]
pub fn vote(clips: &[Probabilities]) -> Option<Gender> {
    if clips.is_empty() {
        return None;
    }
    let mut sums = [0.0_f64; 2];
    for probs in clips {
        // `np.argmax`: the first of equal maxima.
        let top = usize::from(probs[1] > probs[0]);
        sums[top] += f64::from(probs[top]);
    }
    // Python's `max` over `{"male": .., "female": ..}` returns the first maximum, `male`.
    let winner = usize::from(sums[1] >= sums[0]);
    Some(Gender {
        label: LABELS[winner].to_owned(),
        confidence: sums[winner] / clips.len() as f64,
        windows: u32::try_from(clips.len()).unwrap_or(u32::MAX),
    })
}

/// The model and the policy together: what a stage holds to answer `request_gender`.
#[derive(Clone)]
pub struct SpeakerGender {
    classifier: Arc<dyn GenderClassifier>,
    policy: GenderPolicy,
    /// The card memory the classifier holds, released when the last clone is dropped.
    leases: Arc<Vec<ot_engine_gpu::Lease>>,
}

impl std::fmt::Debug for SpeakerGender {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SpeakerGender")
            .field("policy", &self.policy)
            .finish_non_exhaustive()
    }
}

impl SpeakerGender {
    /// `classifier` under `policy`.
    #[must_use]
    pub fn new(classifier: Arc<dyn GenderClassifier>, policy: GenderPolicy) -> Self {
        Self {
            classifier,
            policy,
            leases: Arc::new(Vec::new()),
        }
    }

    /// This model holding `leases` of the card's ledger for as long as any clone of it lives.
    #[must_use]
    pub fn holding(mut self, leases: Vec<ot_engine_gpu::Lease>) -> Self {
        self.leases = Arc::new(leases);
        self
    }

    /// The policy in force.
    #[must_use]
    pub const fn policy(&self) -> GenderPolicy {
        self.policy
    }

    /// One verdict per group of spans, aligned with `groups`; `None` for a group with no clip
    /// long enough to vote. `audio` is the whole recording, 16 kHz mono.
    ///
    /// A clip the model fails on is skipped with a warning and the rest still vote.
    ///
    /// # Errors
    ///
    /// [`GenderError::Cancelled`] when `cancel` fires between calls to the model (batches of up to
    /// 16 clips), and
    /// [`GenderError::DeviceFault`] when the model reports it.
    pub fn classify_groups(
        &self,
        audio: &[f32],
        groups: &[Vec<(f64, f64)>],
        cancel: &CancellationToken,
    ) -> Result<Vec<Option<Gender>>, GenderError> {
        let mut windows: Vec<(usize, &[f32])> = Vec::new();
        for (group, spans) in groups.iter().enumerate() {
            for (start_s, end_s) in select_windows(spans, self.policy) {
                let (start, end) = (sample(start_s, audio.len()), sample(end_s, audio.len()));
                if end.saturating_sub(start) >= MIN_SAMPLES {
                    windows.push((group, &audio[start..end]));
                }
            }
        }
        let mut clips: Vec<Vec<Probabilities>> = vec![Vec::new(); groups.len()];
        for batch in windows.chunks(CLASSIFY_BATCH) {
            if cancel.is_cancelled() {
                return Err(GenderError::Cancelled);
            }
            let shown: Vec<&[f32]> = batch.iter().map(|(_, clip)| *clip).collect();
            for ((group, _), answer) in batch.iter().zip(self.classifier.classify_many(&shown)) {
                match answer {
                    Ok(probs) => clips[*group].push(probs),
                    Err(e @ (GenderError::DeviceFault(_) | GenderError::Cancelled)) => {
                        return Err(e);
                    }
                    Err(e) => {
                        tracing::warn!(error = %e, "a gender clip failed; the rest still vote");
                    }
                }
            }
        }
        Ok(clips.iter().map(|probs| vote(probs)).collect())
    }
}

/// The sample at `seconds`, rounded like the `Embed` windows are and clamped to the recording.
fn sample(seconds: f64, len: usize) -> usize {
    ((seconds * SAMPLE_RATE).round() as usize).min(len)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn policy() -> GenderPolicy {
        GenderPolicy::default()
    }

    #[test]
    fn a_cap_below_the_python_floor_is_refused() {
        assert!(GenderPolicy::new(1.99).is_err());
        assert!(GenderPolicy::new(f64::NAN).is_err());
        assert_eq!(
            GenderPolicy::new(2.0).map(|p| p.max_clip_seconds()),
            Ok(2.0)
        );
    }

    #[test]
    fn adjacent_spans_merge_within_the_gap_and_not_beyond_it() {
        let w = select_windows(&[(0.0, 2.0), (2.5, 4.0), (4.6, 6.0)], policy());
        assert_eq!(
            w,
            vec![(0.0, 4.0), (4.6, 6.0)],
            "0.5 s merges, 0.6 s does not"
        );
    }

    #[test]
    fn the_five_longest_spans_are_kept_longest_first() {
        let spans: Vec<(f64, f64)> = (0..7)
            .map(|i| {
                let start = f64::from(i) * 10.0;
                (start, start + 1.0 + f64::from(i))
            })
            .collect();
        let w = select_windows(&spans, policy());
        let lengths: Vec<f64> = w.iter().map(|(s, e)| e - s).collect();
        assert_eq!(lengths, vec![7.0, 6.0, 5.0, 4.0, 3.0]);
    }

    #[test]
    fn equal_lengths_keep_time_order() {
        let w = select_windows(&[(20.0, 22.0), (0.0, 2.0), (10.0, 12.0)], policy());
        assert_eq!(w, vec![(0.0, 2.0), (10.0, 12.0), (20.0, 22.0)]);
    }

    #[test]
    fn spans_under_half_a_second_are_dropped_and_half_a_second_stays() {
        assert!(select_windows(&[(0.0, 0.49)], policy()).is_empty());
        assert_eq!(select_windows(&[(0.0, 0.5)], policy()), vec![(0.0, 0.5)]);
    }

    #[test]
    fn a_long_turn_is_cut_around_its_midpoint() {
        let w = select_windows(&[(10.0, 70.0)], policy());
        assert_eq!(w, vec![(30.0, 50.0)]);
        let exact = select_windows(&[(0.0, 20.0)], policy());
        assert_eq!(exact, vec![(0.0, 20.0)], "at the cap is left alone");
    }

    #[test]
    fn unusable_spans_are_dropped() {
        let w = select_windows(
            &[(f64::NAN, 1.0), (3.0, 3.0), (5.0, 4.0), (1.0, 3.0)],
            policy(),
        );
        assert_eq!(w, vec![(1.0, 3.0)]);
    }

    #[test]
    fn the_vote_sums_the_winning_probability_and_divides_by_all_clips() {
        // Clip 1 votes male 0.9, clip 2 female 0.6, clip 3 male 0.7: male 1.6 of 3 clips.
        let v = vote(&[[0.1, 0.9], [0.6, 0.4], [0.3, 0.7]]).expect("a verdict");
        assert_eq!(v.label, "male");
        assert!((v.confidence - (0.9_f32 as f64 + 0.7_f32 as f64) / 3.0).abs() < 1e-9);
        assert_eq!(v.windows, 3);
    }

    #[test]
    fn a_tie_goes_to_male_as_in_python() {
        let v = vote(&[[0.75, 0.25], [0.25, 0.75]]).expect("a verdict");
        assert_eq!(v.label, "male");
        // Equal probabilities inside one clip vote for the first label, female.
        let v = vote(&[[0.5, 0.5]]).expect("a verdict");
        assert_eq!((v.label.as_str(), v.confidence), ("female", 0.5));
    }

    #[test]
    fn no_clip_no_verdict() {
        assert_eq!(vote(&[]), None);
    }
}
