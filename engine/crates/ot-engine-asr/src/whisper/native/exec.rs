//! The executor on the model's device thread (`resident`): windows of every job share one decode
//! lane, admitted as rows free up and stepped between the runner's polls
//! (`ot_engine_gpu::runner::Continuous`), so files decode together on one loaded model
//! (continuous batching across jobs). Language detections run on a small lane of their own,
//! because a lane shares its suppression rules.
//!
//! Results leave the lane in any order; [`Reorder`] puts each job's back in window order, and
//! the job's [`FileTimeline`] turns them into segments in that order (the word timing carries
//! state from window to window), which then go to the job's sink.

use std::collections::{BTreeMap, HashMap, VecDeque};
use std::ops::Range;
use std::sync::mpsc::SyncSender;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use ot_engine_core::{Class, FairnessKey};
use ot_engine_gpu::WorkGuard;
use ot_engine_gpu::batcher::Batch;
use ot_engine_gpu::runner::Continuous;
use ot_whisper::align::{AlignMatrix, HeadAttention};
use ot_whisper::input::WindowSource;
use ot_whisper::lane::{AlignRequest, LaneDevice, LaneError, LaneWindow, OpenGate, WhisperLane};
use ot_whisper::lid::{language_code, probability};
use ot_whisper::mel::{FRAMES, PadMode};
use ot_whisper::observe::CheckPhase;
use ot_whisper::pipeline::{Delivered, Reorder};
use ot_whisper::reference::model::ModelError;
use ot_whisper::reference::search::{WindowResult as LaneResult, WindowSearch};
use tokio_util::sync::CancellationToken;

use super::alignatt::{self, AlignAttJob};
use super::feed::Feed;
use super::resident::Resident;
use super::segments::{DecodedWindow, FileTimeline};
use super::text::{Prompt, WhisperText};
use crate::backend::{WindowFailure, WindowOutcome, WindowSink};
use crate::calibration::finish_segments;
use crate::error::AsrError;
use crate::types::{LanguageScore, WindowResult, WindowStats};
use crate::{PcmError, PcmRead};

/// The batch key: transcription windows and language detections never share a batch.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Kind {
    /// A window to transcribe.
    Transcribe,
    /// A language detection.
    Detect,
}

/// What a job's windows share.
pub struct JobPlan {
    /// Unique per submission.
    pub id: u64,
    /// Each window's `(offset, duration)` on the speech timeline, seconds.
    pub windows: Vec<(f64, f64)>,
    /// Every speech chunk of the file, `[start, end)` samples, in order.
    pub chunks: Vec<[u64; 2]>,
    /// Duration of the file, seconds.
    pub audio_len_s: f64,
    /// The decoder prompt.
    pub prompt: Prompt,
    /// The search.
    pub search: WindowSearch,
    /// The one window of a live update decoded under AlignAtt, instead of a batch job.
    pub alignatt: Option<AlignAttJob>,
    /// The language the windows decode in.
    pub language: LanguageScore,
    /// The model's timing offset, ms.
    pub offset_ms: i32,
    /// Where results go.
    pub sink: WindowSink,
    /// The job's cancellation.
    pub cancel: CancellationToken,
    /// Admission class of the job.
    pub class: Class,
    /// Round-robin key of the job's owner.
    pub fairness: FairnessKey,
    /// Windows not yet in the batcher, in index order (the feed moves them in).
    pub backlog: Mutex<VecDeque<Work>>,
    /// The job's spool, when its windows are read as they are admitted
    /// ([`WindowAudio::Spans`]).
    pub source: Option<Arc<dyn PcmRead>>,
    /// Counts the job as work of the model in the card's registry for as long as any of its
    /// windows is queued or in flight, so the model is not evicted under it; `None` outside the
    /// registry.
    pub work: Option<WorkGuard>,
}

impl std::fmt::Debug for JobPlan {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("JobPlan")
            .field("id", &self.id)
            .field("windows", &self.windows.len())
            .field("language", &self.language)
            .field("streamed", &self.source.is_some())
            .finish_non_exhaustive()
    }
}

impl JobPlan {
    fn last_index(&self) -> u32 {
        u32::try_from(self.windows.len().saturating_sub(1)).unwrap_or(u32::MAX)
    }
}

/// One unit of work on the runner.
#[derive(Debug)]
pub enum Work {
    /// A transcription window.
    Window {
        /// Its job.
        job: Arc<JobPlan>,
        /// Its index in the job.
        index: u32,
        /// Its audio.
        audio: WindowAudio,
    },
    /// A language detection over the first 30 s of a file's speech.
    Detect {
        /// The probe windows' audio.
        pcm: Vec<Vec<i16>>,
        /// Where the answer goes.
        reply: SyncSender<Result<LanguageScore, AsrError>>,
        /// The job's cancellation: a detection cancelled while it waited is not run.
        cancel: CancellationToken,
        /// Counts the detection as work of the model in the card's registry (as
        /// [`JobPlan::work`]).
        work: Option<WorkGuard>,
    },
}

/// A window's audio: read at submission, or read from the job's spool when the lane admits it,
/// so a queued window holds only its spans and a long file never sits in host memory whole.
#[derive(Debug)]
pub enum WindowAudio {
    /// s16 at 16 kHz, its spans laid end to end.
    Read(Vec<i16>),
    /// `[start, end)` sample spans of [`JobPlan::source`].
    Spans(Vec<Range<u64>>),
}

/// The audio of `spans`, laid end to end, as s16.
///
/// # Errors
///
/// The read's error.
pub fn read_spans(pcm: &dyn PcmRead, spans: &[Range<u64>]) -> Result<Vec<i16>, PcmError> {
    let total: u64 = spans.iter().map(|s| s.end.saturating_sub(s.start)).sum();
    let mut out = vec![0; usize::try_from(total).unwrap_or(usize::MAX)];
    let mut at = 0;
    for span in spans {
        let n = usize::try_from(span.end.saturating_sub(span.start)).unwrap_or(0);
        pcm.read_s16(span.clone(), &mut out[at..at + n])?;
        at += n;
    }
    Ok(out)
}

/// Log-mel features of windows of s16 audio: `[n_mels][3000]` each, faster-whisper's padding.
pub trait Featurize {
    /// Mel bins.
    fn n_mels(&self) -> usize;
    /// The features of `pcm`, padded as `mode` says.
    ///
    /// # Errors
    ///
    /// The front end or the device failed.
    fn features(&self, pcm: &[Vec<i16>], mode: PadMode) -> Result<Vec<Vec<f32>>, AsrError>;

    /// The lane ran dry: a moment to persist what the run learnt (the tune file).
    fn idle(&self) {}

    /// The window of `spans` of `job`'s spool as device PCM, with the bytes uploaded for it
    /// (pages it is the first to need), or `None` to featurise it on the host: a front end
    /// without device input, or pages that cannot be placed now.
    fn device_window(
        &self,
        job: &Arc<JobPlan>,
        spans: &[Range<u64>],
    ) -> Option<(WindowSource, u64)> {
        let _ = (job, spans);
        None
    }
}

/// What travels with a window through the lane.
#[derive(Debug)]
pub struct Tag {
    job: Arc<JobPlan>,
    index: u32,
    admitted: Instant,
    queued: Duration,
    h2d_bytes: u64,
}

/// Told once when the device fails (the engine trips its fault latch there); shared by the
/// device thread, its link and the executor.
pub type OnFault = Arc<dyn Fn(&str) + Send + Sync>;

/// The decode lane (windows tagged with their job) and the detection lane.
pub type Lanes<D, L> = (WhisperLane<D, Tag>, WhisperLane<L, ()>);

/// A window featurised on the host: its job, index, PCM and time queued.
type HostWindow = (Arc<JobPlan>, u32, Vec<i16>, Duration);

/// The decode lane, the detection lane and the jobs in flight.
pub struct Exec<D: LaneDevice, L: LaneDevice, F: Featurize> {
    lane: WhisperLane<D, Tag>,
    lid: WhisperLane<L, ()>,
    lid_search: WindowSearch,
    features: F,
    text: Arc<WhisperText>,
    reorder: Reorder<Tag>,
    timelines: HashMap<u64, FileTimeline>,
    in_flight: BTreeMap<(u64, u32), Arc<JobPlan>>,
    broken: Option<String>,
    on_fault: OnFault,
    feed: Arc<Feed>,
}

impl<D: LaneDevice, L: LaneDevice, F: Featurize> std::fmt::Debug for Exec<D, L, F> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Exec")
            .field("in_flight", &self.in_flight.len())
            .field("broken", &self.broken)
            .finish_non_exhaustive()
    }
}

/// The longest a detection may take, in lane advances.
const MAX_DETECT_ADVANCES: usize = 64;

impl<D: LaneDevice, L: LaneDevice, F: Featurize> Exec<D, L, F> {
    /// An executor over a decode lane and a detection lane. `on_fault` is told once when the
    /// device fails; every later window then fails at once. `feed` is pumped after every batch
    /// taken from the batcher.
    pub fn new(
        (lane, lid): Lanes<D, L>,
        lid_search: WindowSearch,
        features: F,
        text: Arc<WhisperText>,
        (on_fault, feed): (OnFault, Arc<Feed>),
    ) -> Self {
        Self {
            lane,
            lid,
            lid_search,
            features,
            text,
            reorder: Reorder::default(),
            timelines: HashMap::new(),
            in_flight: BTreeMap::new(),
            broken: None,
            on_fault,
            feed,
        }
    }

    fn fail(&mut self, job: &Arc<JobPlan>, index: u32, error: LaneError) {
        let tag = Tag {
            job: Arc::clone(job),
            index,
            admitted: Instant::now(),
            queued: Duration::ZERO,
            h2d_bytes: 0,
        };
        self.push(tag, index, Err(error), (None, None));
    }

    fn push(
        &mut self,
        tag: Tag,
        index: u32,
        result: Result<LaneResult, LaneError>,
        (alignment, capture): (Option<AlignMatrix>, Option<HeadAttention>),
    ) {
        let last = index == tag.job.last_index();
        let job = tag.job.id;
        self.in_flight.remove(&(job, index));
        self.reorder.push(
            Delivered {
                job,
                index,
                tag,
                result,
                alignment,
                capture,
            },
            last,
        );
    }

    fn admit_windows(&mut self, items: Vec<(Work, Duration)>) {
        let started = Instant::now();
        let mut take = Vec::new();
        for (work, queued) in items {
            let Work::Window { job, index, audio } = work else {
                continue;
            };
            if let Some(reason) = self.broken.clone() {
                self.fail(&job, index, LaneError::Device(reason));
            } else if job.cancel.is_cancelled() {
                self.fail(&job, index, LaneError::Fit("the job was cancelled".into()));
            } else {
                // A live AlignAtt update is padded as the reference pads it, which the device
                // front end of the batched pipeline does not do.
                let device = match &audio {
                    WindowAudio::Spans(spans) if job.alignatt.is_none() => {
                        self.features.device_window(&job, spans)
                    }
                    WindowAudio::Spans(_) | WindowAudio::Read(_) => None,
                };
                match device {
                    Some((input, uploaded)) => {
                        self.admit_one((job, index), input, uploaded, queued)
                    }
                    None => match window_audio(&job, audio) {
                        Ok(pcm) => take.push((job, index, pcm, queued)),
                        Err(e) => self.fail(&job, index, e),
                    },
                }
            }
        }
        let (live, batch): (Vec<_>, Vec<_>) =
            take.into_iter().partition(|t| t.0.alignatt.is_some());
        let featurised =
            self.featurise(batch, PadMode::FeaturesZero) + self.featurise(live, PadMode::AudioZero);
        let observer = self.lane.observer();
        if featurised > 0.0 {
            observer.check_phase(CheckPhase::Featurise, featurised);
        }
        let admit = started.elapsed().as_secs_f64() - featurised;
        observer.check_phase(CheckPhase::Admit, admit.max(0.0));
        self.deliver();
    }

    /// Featurises the windows of `take` on the host, padded as `mode` says, and admits them;
    /// returns the seconds the features took.
    fn featurise(&mut self, mut take: Vec<HostWindow>, mode: PadMode) -> f64 {
        if take.is_empty() {
            return 0.0;
        }
        let pcm: Vec<Vec<i16>> = take.iter_mut().map(|t| std::mem::take(&mut t.2)).collect();
        let started = Instant::now();
        let features = self.features.features(&pcm, mode);
        let seconds = started.elapsed().as_secs_f64();
        match features {
            Ok(features) => {
                for ((job, index, _, queued), (feats, audio)) in
                    take.into_iter().zip(features.into_iter().zip(&pcm))
                {
                    let h2d = (audio.len() * 2 + feats.len() * 2) as u64;
                    let input = Arc::<[f32]>::from(feats).into();
                    self.admit_one((job, index), input, h2d, queued);
                }
            }
            Err(e) => {
                for (job, index, _, _) in take {
                    self.fail(&job, index, LaneError::Device(e.to_string()));
                }
            }
        }
        seconds
    }

    #[expect(
        clippy::cast_possible_truncation,
        clippy::cast_sign_loss,
        reason = "int(ceil(duration) * 100) mel frames of a window of at most 30 s"
    )]
    fn admit_one(
        &mut self,
        (job, index): (Arc<JobPlan>, u32),
        input: WindowSource,
        h2d_bytes: u64,
        queued: Duration,
    ) {
        let duration = job.windows.get(index as usize).map_or(0.0, |w| w.1);
        let window = LaneWindow {
            input,
            prompt: job.prompt.tokens.clone(),
            search: job.search.clone(),
            // An AlignAtt update times its words by the attention it captured while decoding; a
            // batch window replays its best hypothesis for the word alignment.
            align: job.alignatt.is_none().then(|| AlignRequest {
                start_sequence: job.prompt.start_sequence.clone(),
                num_frames: (duration.ceil() * 100.0) as usize,
            }),
            capture: job.alignatt.is_some(),
            tag: Tag {
                job: Arc::clone(&job),
                index,
                admitted: Instant::now(),
                queued,
                h2d_bytes,
            },
        };
        self.in_flight.insert((job.id, index), Arc::clone(&job));
        if let Err(rejected) = self.lane.admit(window) {
            let (tag, error) = (rejected.window.tag, rejected.error);
            self.push(tag, index, Err(error), (None, None));
        }
    }

    /// Hands every result now in order to its job.
    fn deliver(&mut self) {
        let started = Instant::now();
        let mut delivered = false;
        for d in self.reorder.drain() {
            delivered = true;
            let job = Arc::clone(&d.tag.job);
            let outcome = self.outcome(&job, d);
            if !job.cancel.is_cancelled() {
                // The receiver is gone when the job ended; the result has no reader then.
                let _ = job.sink.blocking_send(outcome);
            }
        }
        if delivered {
            self.lane
                .observer()
                .check_phase(CheckPhase::Deliver, started.elapsed().as_secs_f64());
        }
    }

    fn outcome(&mut self, job: &Arc<JobPlan>, d: Delivered<Tag>) -> WindowOutcome {
        let index = d.index;
        let last = index == job.last_index();
        let result = self.window_result(job, d);
        if last {
            self.timelines.remove(&job.id);
        }
        result.map_err(|error| WindowFailure { index, error })
    }

    #[expect(
        clippy::cast_precision_loss,
        reason = "token counts are far below 2^23"
    )]
    fn window_result(
        &mut self,
        job: &Arc<JobPlan>,
        d: Delivered<Tag>,
    ) -> Result<WindowResult, AsrError> {
        if let Some(live) = &job.alignatt {
            return self.alignatt_result(job, live, d);
        }
        let decoded = d.result.map_err(|e| AsrError::Backend(e.to_string()))?;
        let alignment = d.alignment.ok_or_else(|| {
            AsrError::Backend("the window came back without its alignment".into())
        })?;
        let best = decoded
            .hypotheses
            .first()
            .ok_or_else(|| AsrError::Backend("the window has no hypothesis".into()))?;
        let (offset_s, duration_s) = job
            .windows
            .get(d.index as usize)
            .copied()
            .unwrap_or_default();
        let n = best.tokens.len() as f32;
        // faster-whisper: cum_logprob = score * len ^ length_penalty, avg = cum / (len + 1).
        let length_penalty = job.search.length_penalty;
        let avg_logprob = best.score * n.powf(length_penalty) / (n + 1.0);
        let non_finite = alignment.non_finite();
        if non_finite > 0 {
            tracing::warn!(
                job = job.id,
                window = d.index,
                model = %self.text.manifest().source.repository,
                values = non_finite,
                "the window's alignment matrix has values that are not finite; they count as 0"
            );
        }
        let timeline = self
            .timelines
            .entry(job.id)
            .or_insert_with(|| FileTimeline::new(&job.chunks, job.audio_len_s));
        let segments = timeline.window(
            &self.text,
            &job.language.code,
            &DecodedWindow {
                tokens: &best.tokens,
                alignment: &alignment,
                offset_s,
                duration_s,
                avg_logprob,
                no_speech_prob: decoded.no_speech_prob,
            },
        )?;
        let probs = &alignment.text_token_probs;
        let mean_token_confidence = if probs.is_empty() {
            0.0
        } else {
            probs.iter().sum::<f32>() / probs.len() as f32
        };
        let features_d2h = (self.features.n_mels() * FRAMES * 2) as u64;
        Ok(WindowResult {
            index: d.index,
            segments: finish_segments(segments, job.offset_ms, job.audio_len_s)?,
            language: Some(job.language.clone()),
            mean_token_confidence,
            stats: WindowStats {
                queue_s: d.tag.queued.as_secs_f64(),
                compute_s: d.tag.admitted.elapsed().as_secs_f64(),
                h2d_bytes: d.tag.h2d_bytes,
                d2h_bytes: features_d2h + alignment.d2h_bytes() as u64,
            },
            alignatt: None,
        })
    }

    /// The result of a live AlignAtt update: the words of the tokens the policy kept, timed by
    /// the attention the row captured ([`alignatt::result`]).
    fn alignatt_result(
        &self,
        job: &Arc<JobPlan>,
        live: &AlignAttJob,
        d: Delivered<Tag>,
    ) -> Result<WindowResult, AsrError> {
        let decoded = d.result.map_err(|e| AsrError::Backend(e.to_string()))?;
        let capture = d.capture.ok_or_else(|| {
            AsrError::Backend("the update came back without its attention".into())
        })?;
        let (_, duration_s) = job
            .windows
            .get(d.index as usize)
            .copied()
            .unwrap_or_default();
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "at most 30 s of samples"
        )]
        let samples = (duration_s * 16_000.0).round() as usize;
        let update = alignatt::Update {
            job: live,
            prompt: &job.prompt.tokens,
            language: &job.language.code,
            samples,
        };
        let (segments, outcome) = alignatt::result(&self.text, &update, &decoded, &capture)?;
        let mean_token_confidence = segments
            .first()
            .and_then(|s| s.words.first())
            .map_or(0.0, |w| w.probability);
        let features_d2h = (self.features.n_mels() * FRAMES * 2) as u64;
        Ok(WindowResult {
            index: d.index,
            segments: finish_segments(segments, job.offset_ms, job.audio_len_s)?,
            language: Some(job.language.clone()),
            mean_token_confidence,
            stats: WindowStats {
                queue_s: d.tag.queued.as_secs_f64(),
                compute_s: d.tag.admitted.elapsed().as_secs_f64(),
                h2d_bytes: d.tag.h2d_bytes,
                d2h_bytes: features_d2h + capture.d2h_bytes() as u64,
            },
            alignatt: Some(outcome),
        })
    }

    fn detect(&mut self, pcm: &[Vec<i16>]) -> Result<LanguageScore, AsrError> {
        if let Some(reason) = &self.broken {
            return Err(AsrError::Backend(reason.clone()));
        }
        let features = self.features.features(pcm, PadMode::FeaturesZero)?;
        let frames: Vec<usize> = pcm
            .iter()
            .map(|p| {
                PadMode::FeaturesZero
                    .frames(p.len())
                    .map_or(0, |f| f.out_frames)
            })
            .collect();
        let window = LaneWindow {
            input: Arc::<[f32]>::from(detection_features(
                &features,
                &frames,
                self.features.n_mels(),
            ))
            .into(),
            prompt: ot_whisper::lid::language_prompt(self.text.manifest()),
            search: self.lid_search.clone(),
            align: None,
            capture: false,
            tag: (),
        };
        self.lid
            .admit(window)
            .map_err(|r| AsrError::Backend(r.error.to_string()))?;
        for _ in 0..MAX_DETECT_ADVANCES {
            let advance = self
                .lid
                .advance(&mut OpenGate)
                .map_err(|e| AsrError::Backend(e.to_string()))?;
            if let Some(done) = advance.finished.into_iter().next() {
                let result = done.result.map_err(|e| AsrError::Backend(e.to_string()))?;
                let best = result
                    .hypotheses
                    .first()
                    .ok_or_else(|| AsrError::Backend("the detection has no hypothesis".into()))?;
                let token = best.tokens.first().copied().unwrap_or(u32::MAX);
                let code = language_code(self.text.manifest(), token).ok_or_else(|| {
                    AsrError::Backend(format!("the detection chose token {token}, not a language"))
                })?;
                return Ok(LanguageScore {
                    code: code.to_owned(),
                    probability: probability(best.score),
                });
            }
        }
        Err(AsrError::Backend("the detection did not finish".into()))
    }

    fn device_failed(&mut self, error: &LaneError) {
        let reason = format!("the native Whisper device failed: {error}");
        (self.on_fault)(&reason);
        self.broken = Some(reason.clone());
        let stranded: Vec<((u64, u32), Arc<JobPlan>)> =
            std::mem::take(&mut self.in_flight).into_iter().collect();
        for ((_, index), job) in stranded {
            self.fail(&job, index, LaneError::Device(reason.clone()));
        }
        self.deliver();
    }
}

/// The detection input: each probe window's own frames laid end to end, the first 3000 kept,
/// one frame of -1.5 after the last when they do not fill the window, zeros after that
/// (`np.concatenate(features + [np.full((n_mels, 1), -1.5)])`, then `pad_or_trim`).
#[must_use]
pub fn detection_features(windows: &[Vec<f32>], frames: &[usize], n_mels: usize) -> Vec<f32> {
    let mut out = vec![0.0_f32; n_mels * FRAMES];
    let mut t = 0;
    'windows: for (features, &valid) in windows.iter().zip(frames) {
        for frame in 0..valid.min(FRAMES) {
            if t == FRAMES {
                break 'windows;
            }
            for m in 0..n_mels {
                out[m * FRAMES + t] = features.get(m * FRAMES + frame).copied().unwrap_or(0.0);
            }
            t += 1;
        }
    }
    if t < FRAMES {
        for m in 0..n_mels {
            out[m * FRAMES + t] = -1.5;
        }
    }
    out
}

/// Fails every item of `batch` without a device: each window's job gets `error` for that window,
/// each detection its caller.
pub(crate) fn reject(batch: Batch<Work, Kind>, error: &dyn Fn() -> AsrError) {
    for item in batch.items {
        match item.item {
            Work::Window { job, index, .. } => {
                if !job.cancel.is_cancelled() {
                    // The receiver is gone when the job ended; the failure has no reader then.
                    let _ = job.sink.blocking_send(Err(WindowFailure {
                        index,
                        error: error(),
                    }));
                }
            }
            Work::Detect { reply, .. } => {
                // The caller may have given up waiting; the answer then has no reader.
                let _ = reply.send(Err(error()));
            }
        }
    }
}

/// A window's samples: as submitted, or read now from the job's spool.
fn window_audio(job: &JobPlan, audio: WindowAudio) -> Result<Vec<i16>, LaneError> {
    let unreadable =
        |e: &dyn std::fmt::Display| LaneError::Model(ModelError::Shape(format!("PCM window: {e}")));
    match audio {
        WindowAudio::Read(pcm) => Ok(pcm),
        WindowAudio::Spans(spans) => {
            let source = job
                .source
                .as_ref()
                .ok_or_else(|| unreadable(&"the job has no spool to read its window from"))?;
            read_spans(&**source, &spans).map_err(|e| unreadable(&e))
        }
    }
}

impl<D: LaneDevice, L: LaneDevice, F: Featurize> Continuous<Work, Kind> for Exec<D, L, F> {
    fn room(&self) -> u32 {
        if self.broken.is_some() {
            return u32::MAX;
        }
        u32::try_from(self.lane.free_groups()).unwrap_or(u32::MAX)
    }

    fn admit(&mut self, batch: Batch<Work, Kind>) {
        // Taking the batch freed room in the batcher's queue: waiting windows may enter now.
        self.feed.pump();
        match batch.key {
            Kind::Transcribe => {
                self.admit_windows(
                    batch
                        .items
                        .into_iter()
                        .map(|i| (i.item, i.queued))
                        .collect(),
                );
            }
            Kind::Detect => {
                for item in batch.items {
                    if let Work::Detect {
                        pcm, reply, cancel, ..
                    } = item.item
                    {
                        // The caller gave up (its window passed its deadline): nobody reads it.
                        let answer = if cancel.is_cancelled() {
                            Err(AsrError::Cancelled)
                        } else {
                            self.detect(&pcm)
                        };
                        // The caller may have given up waiting; the answer then has no reader.
                        let _ = reply.send(answer);
                    }
                }
            }
        }
    }

    fn step(&mut self) -> bool {
        if self.broken.is_some() || self.lane.is_idle() {
            return false;
        }
        match self.lane.advance(&mut OpenGate) {
            Ok(advance) => {
                for done in advance.finished {
                    let index = done.tag.index;
                    self.push(done.tag, index, done.result, (done.alignment, done.capture));
                }
                self.deliver();
                let busy = !self.lane.is_idle();
                if !busy {
                    self.features.idle();
                }
                busy
            }
            Err(e) => {
                self.device_failed(&e);
                false
            }
        }
    }
}

impl<D: LaneDevice, L: LaneDevice, F: Featurize> Resident for Exec<D, L, F> {
    fn busy(&self) -> bool {
        self.broken.is_none() && !self.lane.is_idle()
    }
}
