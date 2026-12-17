//! The gender window policy against the fixture the Python task is pinned to
//! (`7ab05ad58:backend/tests/unit/test_gender_policy_golden.py`): the windows chosen, the clips the model
//! is shown, and the verdict, on fixed inputs.

#![expect(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "test code; a failed unwrap is a failed test"
)]

use std::collections::VecDeque;
use std::sync::{Arc, Mutex};

use ot_engine_diar::gender::{Probabilities, select_windows};
use ot_engine_diar::{GenderClassifier, GenderError, GenderPolicy, SpeakerGender};
use serde_json::Value;
use tokio_util::sync::CancellationToken;

/// Answers from a script, in call order, and records the length of every clip it is shown.
struct Scripted {
    answers: Mutex<VecDeque<Result<Probabilities, GenderError>>>,
    clips: Mutex<Vec<usize>>,
}

impl Scripted {
    fn new(answers: impl IntoIterator<Item = Result<Probabilities, GenderError>>) -> Arc<Self> {
        Arc::new(Self {
            answers: Mutex::new(answers.into_iter().collect()),
            clips: Mutex::default(),
        })
    }

    fn clips(&self) -> Vec<usize> {
        self.clips.lock().unwrap().clone()
    }
}

impl GenderClassifier for Scripted {
    fn classify(&self, clip: &[f32]) -> Result<Probabilities, GenderError> {
        self.clips.lock().unwrap().push(clip.len());
        self.answers
            .lock()
            .unwrap()
            .pop_front()
            .expect("the model was called more often than the script allows")
    }
}

fn pair(v: &Value) -> (f64, f64) {
    let a = v.as_array().unwrap();
    (a[0].as_f64().unwrap(), a[1].as_f64().unwrap())
}

fn cases() -> Vec<Value> {
    let text = include_str!("fixtures/gender_policy.json");
    serde_json::from_str::<Value>(text).unwrap()["cases"]
        .as_array()
        .unwrap()
        .clone()
}

#[test]
fn every_fixture_case_matches_the_python_task() {
    let cases = cases();
    assert!(cases.len() >= 12, "the fixture lost cases");
    for case in cases {
        let name = case["name"].as_str().unwrap();
        let policy = GenderPolicy::new(case["max_clip_seconds"].as_f64().unwrap()).unwrap();
        let spans: Vec<(f64, f64)> = case["spans"].as_array().unwrap().iter().map(pair).collect();

        let windows = select_windows(&spans, policy);
        let want: Vec<(f64, f64)> = case["expected_windows"]
            .as_array()
            .unwrap()
            .iter()
            .map(pair)
            .collect();
        assert_eq!(windows, want, "{name}: windows");

        let answers = case["window_probs"].as_array().unwrap().iter().map(|p| {
            let p = p.as_array().unwrap();
            Ok([p[0].as_f64().unwrap() as f32, p[1].as_f64().unwrap() as f32])
        });
        let model = Scripted::new(answers);
        // Audio long enough for every window; the model only sees lengths.
        let audio = vec![0.0_f32; 200 * 16_000];
        let got = SpeakerGender::new(model.clone(), policy)
            .classify_groups(&audio, &[spans], &CancellationToken::new())
            .unwrap()
            .remove(0);

        let clips: Vec<usize> = case["expected_clip_samples"]
            .as_array()
            .unwrap()
            .iter()
            .map(|n| usize::try_from(n.as_u64().unwrap()).unwrap())
            .collect();
        assert_eq!(model.clips(), clips, "{name}: clip lengths");
        match (&case["expected"], got) {
            (Value::Null, None) => {}
            (want, Some(got)) => {
                assert_eq!(got.label, want["label"].as_str().unwrap(), "{name}: label");
                assert_eq!(
                    u64::from(got.windows),
                    want["windows"].as_u64().unwrap(),
                    "{name}"
                );
                let c = want["confidence"].as_f64().unwrap();
                assert!(
                    (got.confidence - c).abs() < 1e-9,
                    "{name}: {} vs {c}",
                    got.confidence
                );
            }
            (want, got) => panic!("{name}: expected {want}, got {got:?}"),
        }
    }
}

fn one_second_turns() -> Vec<(f64, f64)> {
    vec![(0.0, 2.0), (10.0, 12.0), (20.0, 22.0)]
}

#[test]
fn a_clip_the_model_fails_on_is_skipped_and_the_rest_vote() {
    let model = Scripted::new([
        Ok([0.2, 0.8]),
        Err(GenderError::Inference("one bad clip".into())),
        Ok([0.4, 0.6]),
    ]);
    let got = SpeakerGender::new(model, GenderPolicy::default())
        .classify_groups(
            &vec![0.0; 30 * 16_000],
            &[one_second_turns()],
            &CancellationToken::new(),
        )
        .unwrap()
        .remove(0)
        .expect("two clips still vote");
    assert_eq!((got.label.as_str(), got.windows), ("male", 2));
}

#[test]
fn a_device_fault_stops_the_classification() {
    let model = Scripted::new([Err(GenderError::DeviceFault("illegal address".into()))]);
    let err = SpeakerGender::new(model.clone(), GenderPolicy::default())
        .classify_groups(
            &vec![0.0; 30 * 16_000],
            &[one_second_turns()],
            &CancellationToken::new(),
        )
        .unwrap_err();
    assert!(matches!(err, GenderError::DeviceFault(_)));
    assert_eq!(model.clips().len(), 1, "nothing runs after a fault");
}

#[test]
fn a_cancelled_job_runs_no_clip() {
    let model = Scripted::new([]);
    let cancel = CancellationToken::new();
    cancel.cancel();
    let err = SpeakerGender::new(model.clone(), GenderPolicy::default())
        .classify_groups(&vec![0.0; 30 * 16_000], &[one_second_turns()], &cancel)
        .unwrap_err();
    assert_eq!(err, GenderError::Cancelled);
    assert!(model.clips().is_empty());
}

#[test]
fn groups_are_answered_in_order_and_a_span_past_the_audio_is_clamped() {
    // Group 0 runs past the end of 3 s of audio and keeps 2 s; group 1 has nothing long enough.
    let model = Scripted::new([Ok([0.9, 0.1])]);
    let got = SpeakerGender::new(model.clone(), GenderPolicy::default())
        .classify_groups(
            &vec![0.0; 3 * 16_000],
            &[vec![(1.0, 9.0)], vec![(0.0, 0.2)]],
            &CancellationToken::new(),
        )
        .unwrap();
    assert_eq!(model.clips(), vec![2 * 16_000]);
    assert_eq!(got[0].as_ref().unwrap().label, "female");
    assert_eq!(got[1], None);
}

/// Answers each call of `classify_many` from a script and records the batch sizes, to show the
/// clips of every group go to the model together and each answer goes back to its own group.
struct Batched {
    sizes: Mutex<Vec<usize>>,
}

impl GenderClassifier for Batched {
    fn classify(&self, _clip: &[f32]) -> Result<Probabilities, GenderError> {
        Err(GenderError::Inference(
            "the policy must send its clips through classify_many".into(),
        ))
    }

    fn classify_many(&self, clips: &[&[f32]]) -> Vec<Result<Probabilities, GenderError>> {
        self.sizes.lock().unwrap().push(clips.len());
        // the clip's length says its group: 2 s clips are female, 3 s clips are male
        clips
            .iter()
            .map(|clip| {
                if clip.len() == 2 * 16_000 {
                    Ok([0.9, 0.1])
                } else {
                    Ok([0.1, 0.9])
                }
            })
            .collect()
    }
}

#[test]
fn the_clips_of_every_group_are_classified_together_and_answered_to_their_group() {
    let model = Arc::new(Batched {
        sizes: Mutex::default(),
    });
    let groups: Vec<Vec<(f64, f64)>> = (0..20)
        .map(|g| {
            let start = f64::from(g) * 10.0;
            if g % 2 == 0 {
                vec![(start, start + 2.0)]
            } else {
                vec![(start, start + 3.0)]
            }
        })
        .collect();
    let got = SpeakerGender::new(model.clone(), GenderPolicy::default())
        .classify_groups(&vec![0.0; 300 * 16_000], &groups, &CancellationToken::new())
        .unwrap();
    // 20 clips, sent 16 and 4
    assert_eq!(*model.sizes.lock().unwrap(), vec![16, 4]);
    for (g, verdict) in got.iter().enumerate() {
        let label = verdict.as_ref().unwrap().label.as_str();
        assert_eq!(
            label,
            if g % 2 == 0 { "female" } else { "male" },
            "group {g}"
        );
    }
}
