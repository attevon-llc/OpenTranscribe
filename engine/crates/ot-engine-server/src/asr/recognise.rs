//! One job's speech recognition: VAD and window planning, language detection when the request
//! names no language, then every window submitted to the shared backend and the results read
//! back in window order. CPU work and the backend's blocking calls run on the blocking pool; the
//! model runs on its runner thread, shared by every job, and reads each window from the job's
//! spool when its lane admits it.

use std::sync::Arc;
use std::time::Instant;

use ot_engine_asr::{
    AsrBackend, AsrOptions, LanguageIdentifier, ModelDescriptor, PcmRead, PcmSource, Segment,
    Submission, WindowSpec, window_channel,
};
use ot_engine_core::{EngineError, JobCtx, StageName};
use ot_engine_proto::v1 as pb;

use super::vad::VadPool;
use crate::ingest::JobPcm;

/// What recognition produced.
#[derive(Debug, Clone, PartialEq)]
pub struct Transcript {
    /// The language decoded in (asked for or detected).
    pub language: String,
    /// Every window's segments, in order.
    pub segments: Vec<pb::Segment>,
}

/// The loaded model, its language identification and the VAD it windows by.
pub struct Recogniser {
    backend: Arc<dyn AsrBackend>,
    lid: Arc<dyn LanguageIdentifier>,
    vad: Arc<VadPool>,
}

impl std::fmt::Debug for Recogniser {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Recogniser").finish_non_exhaustive()
    }
}

async fn blocking<T: Send + 'static>(
    f: impl FnOnce() -> Result<T, EngineError> + Send + 'static,
) -> Result<T, EngineError> {
    tokio::task::spawn_blocking(f)
        .await
        .map_err(|e| EngineError::Internal(format!("a blocking task failed: {e}")))?
}

fn segment(s: &Segment) -> pb::Segment {
    pb::Segment {
        text: s.text.clone(),
        start_s: s.start_s,
        end_s: s.end_s,
        words: s
            .words
            .iter()
            .map(|w| pb::Word {
                word: w.text.clone(),
                start_s: w.start_s,
                end_s: w.end_s,
                probability: f64::from(w.probability),
            })
            .collect(),
    }
}

impl Recogniser {
    /// A recogniser over a loaded backend.
    #[must_use]
    pub fn new(
        backend: Arc<dyn AsrBackend>,
        lid: Arc<dyn LanguageIdentifier>,
        vad: Arc<VadPool>,
    ) -> Self {
        Self { backend, lid, vad }
    }

    /// What live sessions need of this recogniser: its backend, its language identification and
    /// the VAD pool their endpointers lease models from.
    #[must_use]
    pub fn live_source(&self) -> crate::live_asr::LiveAsrSource {
        crate::live_asr::LiveAsrSource {
            backend: Arc::clone(&self.backend),
            identifier: Arc::clone(&self.lid),
            vad: Arc::clone(&self.vad),
        }
    }

    /// The model it runs.
    #[must_use]
    pub fn descriptor(&self) -> &ModelDescriptor {
        self.backend.descriptor()
    }

    /// Recognises a finished recording. Records the `vad` and `asr` stage times on the job.
    ///
    /// # Errors
    ///
    /// The backend's refusal of the options (`INVALID_ARGUMENT`), a full queue
    /// (`RESOURCE_EXHAUSTED`), cancellation, or a failure of the VAD or the model.
    pub async fn run(
        &self,
        ctx: &JobCtx,
        pcm: Arc<dyn JobPcm>,
        opts: AsrOptions,
    ) -> Result<Transcript, EngineError> {
        let started = Instant::now();
        let windows = self.plan(ctx, &pcm, &opts).await?;
        ctx.meter
            .add_stage(StageName::Vad, started.elapsed().as_secs_f64());
        let started = Instant::now();
        let language = match &opts.language {
            Some(code) => code.clone(),
            None => self.detect(ctx, &pcm, &windows).await?,
        };
        let opts = AsrOptions {
            language: Some(language.clone()),
            ..opts
        };
        let segments = self.decode(ctx, pcm, opts, windows).await?;
        ctx.meter
            .add_stage(StageName::Asr, started.elapsed().as_secs_f64());
        Ok(Transcript { language, segments })
    }

    async fn plan(
        &self,
        ctx: &JobCtx,
        pcm: &Arc<dyn JobPcm>,
        opts: &AsrOptions,
    ) -> Result<Vec<WindowSpec>, EngineError> {
        let (vad, pcm, cancel) = (Arc::clone(&self.vad), Arc::clone(pcm), ctx.cancel.clone());
        let mut planner = self.backend.planner(opts);
        blocking(move || {
            let frames = vad.scan(&*pcm, &cancel)?;
            let len = pcm.watermark();
            let mut windows = planner.push(&frames, len);
            windows.extend(planner.finish(len));
            Ok(windows)
        })
        .await
    }

    async fn detect(
        &self,
        ctx: &JobCtx,
        pcm: &Arc<dyn JobPcm>,
        windows: &[WindowSpec],
    ) -> Result<String, EngineError> {
        let (lid, ctx, pcm, probes) = (
            Arc::clone(&self.lid),
            ctx.clone(),
            Arc::clone(pcm),
            windows.to_vec(),
        );
        let found = blocking(move || {
            lid.detect(&ctx, PcmSource::Host(&*pcm), &probes)
                .map_err(EngineError::from)
        })
        .await?;
        found
            .first()
            .and_then(|scores| scores.first())
            .map(|s| s.code.clone())
            .ok_or_else(|| EngineError::Internal("language detection answered nothing".into()))
    }

    async fn decode(
        &self,
        ctx: &JobCtx,
        pcm: Arc<dyn JobPcm>,
        opts: AsrOptions,
        windows: Vec<WindowSpec>,
    ) -> Result<Vec<pb::Segment>, EngineError> {
        let n = windows.len();
        if n == 0 {
            return Ok(Vec::new());
        }
        // Room for every window: the runner thread never waits on this job's reader. The
        // spool goes to the backend, which reads each window as its lane admits it (a backend
        // without that reads them in the call, hence the blocking pool).
        let (sink, mut stream) = window_channel(n);
        let (backend, job) = (Arc::clone(&self.backend), ctx.clone());
        let spool: Arc<dyn PcmRead> = pcm;
        blocking(move || {
            backend
                .submit_shared(&job, spool, &opts, Submission { windows, sink })
                .map_err(EngineError::from)
        })
        .await?;
        let mut segments = Vec::new();
        let mut next = 0_usize;
        while let Some(outcome) = stream.recv().await {
            let window = outcome.map_err(|f| EngineError::from(f.error))?;
            if window.index as usize != next {
                return Err(EngineError::Internal(format!(
                    "window {} arrived where {next} was due",
                    window.index
                )));
            }
            next += 1;
            segments.extend(window.segments.as_slice().iter().map(segment));
        }
        if ctx.cancel.is_cancelled() {
            return Err(EngineError::Cancelled);
        }
        if next != n {
            return Err(EngineError::Unavailable(format!(
                "the recogniser stopped after {next} of {n} windows"
            )));
        }
        Ok(segments)
    }
}
