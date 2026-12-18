//! A scripted backend for tests of the runner, the stages and the routes: no model, no GPU.
//! Compiled for this crate's tests and, through the `test-support` feature, for the server's.

use std::collections::VecDeque;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use crate::backend::{DiarBackend, DiarCapabilities, Finisher};
use crate::error::DiarError;
use crate::live::{LOCAL_SPEAKERS, LocalActivity, MaskedItem};
use crate::result::{RawCentroid, RawDiarization, RawTurn, map_result};
use crate::types::{
    DiarInput, DiarOptions, DiarTimings, Diarization, EMBEDDING_DIM, SpeakerLabel, Vector,
};

/// What the fake saw and counted; shared with the test that built it.
#[derive(Debug, Default)]
pub struct FakeLog {
    /// Model loads (one per `FakeBackend::new`).
    pub loads: AtomicUsize,
    /// Backends dropped (their models freed).
    pub unloads: AtomicUsize,
    /// `infer` calls, with the file ids of each call, in order.
    pub infer_calls: Mutex<Vec<Vec<String>>>,
    /// `embed` calls, with the window count of each call.
    pub embed_calls: Mutex<Vec<usize>>,
    /// `segment` calls, with the window count of each call.
    pub segment_calls: Mutex<Vec<usize>>,
    /// `embed_masked` calls, with the item count of each call.
    pub masked_calls: Mutex<Vec<usize>>,
    /// Everything that happened, in order: `infer:<ids>`, `embed:<windows>`,
    /// `finish_start:<id>`, `finish_end:<id>`.
    pub events: Mutex<Vec<String>>,
}

impl FakeLog {
    /// A fresh log.
    #[must_use]
    pub fn new() -> Arc<Self> {
        Arc::new(Self::default())
    }

    /// The `infer` calls so far.
    #[must_use]
    pub fn infers(&self) -> Vec<Vec<String>> {
        lock(&self.infer_calls).clone()
    }

    /// The ordered event log.
    #[must_use]
    pub fn events(&self) -> Vec<String> {
        lock(&self.events).clone()
    }

    fn event(&self, e: String) {
        lock(&self.events).push(e);
    }

    /// The `embed` call sizes so far.
    #[must_use]
    pub fn embeds(&self) -> Vec<usize> {
        lock(&self.embed_calls).clone()
    }

    /// The `segment` call sizes so far.
    #[must_use]
    pub fn segments(&self) -> Vec<usize> {
        lock(&self.segment_calls).clone()
    }

    /// The `embed_masked` call sizes so far.
    #[must_use]
    pub fn masked(&self) -> Vec<usize> {
        lock(&self.masked_calls).clone()
    }
}

/// Frames of one fake segmentation window (segmentation-3.0's count for 10 s).
pub const FAKE_FRAMES: usize = 589;

/// The fake's voice code: a sample of `voice(k)` belongs to local speaker `k - 1` (1..=3) and 0
/// is silence, so a test scripts who speaks when through the audio itself.
#[must_use]
pub fn voice(k: u8) -> f32 {
    f32::from(k) * 0.1
}

/// The voice a sample carries (0 for silence or anything else).
fn voice_of(sample: f32) -> usize {
    let k = (sample * 10.0).round();
    if (1.0..=LOCAL_SPEAKERS as f32).contains(&k) {
        k as usize
    } else {
        0
    }
}

/// The voice that holds most samples of frame `f` of `window` (0 when silent).
fn frame_voice(window: &[f32], f: usize) -> usize {
    let len = window.len();
    let span = &window[f * len / FAKE_FRAMES..(f + 1) * len / FAKE_FRAMES];
    let mut counts = [0_usize; LOCAL_SPEAKERS + 1];
    for &x in span {
        counts[voice_of(x)] += 1;
    }
    (1..=LOCAL_SPEAKERS)
        .max_by_key(|&k| (counts[k], std::cmp::Reverse(k)))
        .filter(|&k| counts[k] > 0)
        .unwrap_or(0)
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// How the fake behaves; the file id of an input picks the script.
#[derive(Debug, Clone, Default)]
pub struct FakeScript {
    /// Time one `infer` call takes.
    pub infer_delay: Duration,
    /// Time one clustering takes.
    pub finish_delay: Duration,
    /// Time one `embed` call takes.
    pub embed_delay: Duration,
    /// A multi-file `infer` fails as a whole when any input has this file id; the same file
    /// alone fails too.
    pub bad_file: Option<String>,
    /// Make every `infer` fail with a device fault.
    pub device_fault: bool,
    /// Speakers the fake finds (labels `SPEAKER_00`...); 2 when zero.
    pub speakers: usize,
    /// Centroids to omit by label index.
    pub omit_centroids: Vec<usize>,
}

/// The inference the fake hands to its finisher.
#[derive(Debug)]
pub struct FakeInference {
    file_id: String,
    seconds: f64,
}

/// A backend with no model.
pub struct FakeBackend {
    caps: DiarCapabilities,
    script: FakeScript,
    log: Arc<FakeLog>,
    queued_failures: VecDeque<String>,
}

impl std::fmt::Debug for FakeBackend {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("FakeBackend")
            .field("queued_failures", &self.queued_failures.len())
            .finish_non_exhaustive()
    }
}

impl Drop for FakeBackend {
    fn drop(&mut self) {
        self.log.unloads.fetch_add(1, Ordering::SeqCst);
    }
}

impl FakeBackend {
    /// A fake whose loads and calls are recorded in `log`.
    #[must_use]
    pub fn new(script: FakeScript, log: Arc<FakeLog>) -> Self {
        log.loads.fetch_add(1, Ordering::SeqCst);
        Self {
            caps: DiarCapabilities {
                mode: "cpu".into(),
                segmentation_math: "fp32".into(),
                embedding_math: "fp32".into(),
                model_revision: "fake/0".into(),
                min_embed_samples: 400,
                step_samples: 16_000,
                batch_windows: 32,
                window_samples: 160_000,
            },
            script,
            log,
            queued_failures: VecDeque::new(),
        }
    }

    /// Makes the next `infer` of this file id fail once.
    pub fn fail_once(&mut self, file_id: &str) {
        self.queued_failures.push_back(file_id.to_owned());
    }

    fn infer_one(&mut self, input: &DiarInput<'_>) -> Result<FakeInference, DiarError> {
        if self.script.device_fault {
            return Err(DiarError::DeviceFault("scripted device fault".into()));
        }
        if self.script.bad_file.as_deref() == Some(input.file_id) {
            return Err(DiarError::Inference(format!("{} is bad", input.file_id)));
        }
        if let Some(pos) = self.queued_failures.iter().position(|f| f == input.file_id) {
            self.queued_failures.remove(pos);
            return Err(DiarError::Inference("scripted failure".into()));
        }
        Ok(FakeInference {
            file_id: input.file_id.to_owned(),
            seconds: input.audio.len() as f64 / 16_000.0,
        })
    }
}

impl DiarBackend for FakeBackend {
    type Inference = FakeInference;

    fn capabilities(&self) -> &DiarCapabilities {
        &self.caps
    }

    fn infer(&mut self, inputs: &[DiarInput<'_>]) -> Vec<Result<FakeInference, DiarError>> {
        let ids: Vec<String> = inputs.iter().map(|i| i.file_id.to_owned()).collect();
        self.log.event(format!("infer:{}", ids.join(",")));
        lock(&self.log.infer_calls).push(ids);
        std::thread::sleep(self.script.infer_delay);
        if inputs.len() > 1
            && let Some(bad) = &self.script.bad_file
            && inputs.iter().any(|i| i.file_id == bad)
        {
            return inputs
                .iter()
                .map(|_| Err(DiarError::Inference("the batch failed".into())))
                .collect();
        }
        inputs.iter().map(|i| self.infer_one(i)).collect()
    }

    fn embed(&mut self, windows: &[&[f32]]) -> Vec<Result<Vector, DiarError>> {
        self.log.event(format!("embed:{}", windows.len()));
        lock(&self.log.embed_calls).push(windows.len());
        std::thread::sleep(self.script.embed_delay);
        windows
            .iter()
            .map(|w| {
                // The first sample picks the axis, so a test can tell windows apart.
                let mut v = [0.0_f32; EMBEDDING_DIM];
                let axis = (w.first().copied().unwrap_or(0.0).abs() as usize) % EMBEDDING_DIM;
                v[axis] = 1.0;
                Ok(v)
            })
            .collect()
    }

    /// Frame `f` is active for the voice most of its samples carry.
    fn segment(&mut self, windows: &[&[f32]]) -> Vec<Result<LocalActivity, DiarError>> {
        self.log.event(format!("segment:{}", windows.len()));
        lock(&self.log.segment_calls).push(windows.len());
        windows
            .iter()
            .map(|w| {
                let mut values = vec![0.0; FAKE_FRAMES * LOCAL_SPEAKERS];
                for f in 0..FAKE_FRAMES {
                    let k = frame_voice(w, f);
                    if k > 0 {
                        values[f * LOCAL_SPEAKERS + k - 1] = 1.0;
                    }
                }
                LocalActivity::new(FAKE_FRAMES, LOCAL_SPEAKERS, values)
            })
            .collect()
    }

    /// The embedding of voice `k` is the unit vector on axis `k`, whatever the mask covers.
    fn embed_masked(
        &mut self,
        windows: &[&[f32]],
        items: &[MaskedItem],
    ) -> Vec<Result<Vector, DiarError>> {
        self.log.event(format!("embed_masked:{}", items.len()));
        lock(&self.log.masked_calls).push(items.len());
        items
            .iter()
            .map(|item| {
                let w = windows
                    .get(item.window)
                    .ok_or_else(|| DiarError::InvalidInput("no such window".into()))?;
                let mut weight = [0.0_f32; LOCAL_SPEAKERS + 1];
                for (f, m) in item.mask.iter().enumerate() {
                    weight[frame_voice(w, f)] += m;
                }
                let k = (1..=LOCAL_SPEAKERS)
                    .max_by(|&a, &b| weight[a].total_cmp(&weight[b]))
                    .unwrap_or(1);
                let mut v = [0.0_f32; EMBEDDING_DIM];
                v[k] = 1.0;
                Ok(v)
            })
            .collect()
    }

    fn finisher(&self) -> Arc<dyn Finisher<FakeInference>> {
        Arc::new(FakeFinisher {
            script: self.script.clone(),
            log: Arc::clone(&self.log),
        })
    }
}

struct FakeFinisher {
    script: FakeScript,
    log: Arc<FakeLog>,
}

impl Finisher<FakeInference> for FakeFinisher {
    fn finish(&self, inf: FakeInference, opts: DiarOptions) -> Result<Diarization, DiarError> {
        self.log.event(format!("finish_start:{}", inf.file_id));
        std::thread::sleep(self.script.finish_delay);
        let speakers = if self.script.speakers == 0 {
            2
        } else {
            self.script.speakers
        };
        let each = inf.seconds / speakers as f64;
        let turn = |i: usize| RawTurn {
            start: each * i as f64,
            end: each * (i + 1) as f64,
            speaker: SpeakerLabel::from_index(i).to_string(),
        };
        let exclusive: Vec<RawTurn> = (0..speakers).map(turn).collect();
        let centroids = (0..speakers)
            .filter(|i| !self.script.omit_centroids.contains(i))
            .map(|i| {
                let mut embedding = vec![0.0; EMBEDDING_DIM];
                embedding[i % EMBEDDING_DIM] = 1.0;
                RawCentroid {
                    label: SpeakerLabel::from_index(i).to_string(),
                    embedding,
                    chunk_count: 3,
                    speech_seconds: each,
                }
            })
            .collect();
        let raw = RawDiarization {
            segments: exclusive.clone(),
            exclusive_segments: exclusive,
            centroids,
            rttm: format!(
                "SPEAKER {} 1 0.000 {:.3} <NA> <NA> SPEAKER_00 <NA> <NA>\n",
                inf.file_id, inf.seconds
            ),
        };
        let out = map_result(raw, opts, DiarTimings::default());
        self.log.event(format!("finish_end:{}", inf.file_id));
        out
    }
}
