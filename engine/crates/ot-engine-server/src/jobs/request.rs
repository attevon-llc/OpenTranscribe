//! `SubmitRequest` to a decoded recording and what to run on it.
//!
//! A request that needs a part this engine did not load (a recogniser, the diarizer, an
//! external transcript, assigned assembly, a waveform) is refused with `FAILED_PRECONDITION`
//! (contract §4.4); the client's `required_features` already stops most of them at `Submit`, and
//! these checks stop a client that did not list them.

use std::collections::BTreeMap;
use std::sync::Arc;

use ot_engine_core::{EngineError, JobCtx, Stage, StageError, StageName};
use ot_engine_diar::DiarOptions;
use ot_engine_proto::v1 as pb;

use super::JobParts;
use super::assigned::AssemblyPlan;
use crate::asr::{Accepted, EarlyScan, Recogniser};
use crate::ingest::{self, Ingest, IngestAsk, JobPcm};

/// The shortest overlap region returned when the request names none (the Python default).
pub(crate) const DEFAULT_OVERLAP_MIN_S: f64 = 0.25;

/// What diarization was asked for.
pub(crate) struct DiarAsk {
    /// Centroids and gender; centroids are also computed when the acoustic re-check needs them.
    pub opts: DiarOptions,
    /// The request asked for the centroids, so they go into the result.
    pub report_centroids: bool,
    /// Return the overlapping-speech regions.
    pub detect_overlap: bool,
    /// Shortest overlap region kept, seconds.
    pub overlap_min_duration_s: f64,
}

impl std::fmt::Debug for DiarAsk {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("DiarAsk")
            .field("detect_overlap", &self.detect_overlap)
            .field("overlap_min_duration_s", &self.overlap_min_duration_s)
            .finish_non_exhaustive()
    }
}

/// A decoded recording and the work the request asks of it.
pub(crate) struct Planned {
    /// The recording.
    pub pcm: Arc<dyn JobPcm>,
    /// Recognition, or `None` for a diarization-only job.
    pub asr: Option<Accepted>,
    /// Diarization, when enabled.
    pub diar: Option<DiarAsk>,
    /// How the result is put together.
    pub assembly: AssemblyPlan,
    /// Waveform peaks from ingest.
    pub waveform: BTreeMap<String, pb::WaveformResolution>,
    /// The job's id, for the RTTM.
    pub file_id: String,
}

impl std::fmt::Debug for Planned {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Planned")
            .field("file_id", &self.file_id)
            .field("asr", &self.asr)
            .field("diar", &self.diar)
            .finish_non_exhaustive()
    }
}

fn unsupported(what: &str, feature: &str) -> EngineError {
    EngineError::FailedPrecondition(format!(
        "{what} needs the feature {feature}, which this engine does not serve"
    ))
}

/// The first stage: checks the request against what is loaded, then fetches and decodes.
pub(crate) struct RequestStage {
    ingest: Option<Arc<dyn Ingest>>,
    recogniser: Option<Arc<Recogniser>>,
    diarizer: bool,
}

impl std::fmt::Debug for RequestStage {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RequestStage")
            .field("diarizer", &self.diarizer)
            .finish_non_exhaustive()
    }
}

impl RequestStage {
    /// A stage over the registered parts.
    #[must_use]
    pub(crate) fn new(parts: &JobParts) -> Self {
        Self {
            ingest: parts.ingest.clone(),
            recogniser: parts.asr.as_ref().map(|a| Arc::clone(&a.recogniser)),
            diarizer: parts.diar.is_some(),
        }
    }

    /// The recognition a request asks for, or `None` for a diarization-only job.
    fn asr(&self, req: &pb::SubmitRequest) -> Result<Option<Accepted>, EngineError> {
        let asr = req.asr.clone().unwrap_or_default();
        match asr.family() {
            pb::AsrFamily::Unspecified => Err(ingest::invalid("asr.family is unspecified")),
            pb::AsrFamily::External => {
                if req
                    .external_transcript
                    .as_ref()
                    .is_some_and(|t| !t.segments.is_empty())
                {
                    return Err(unsupported(
                        "an external transcript",
                        "jobs.external_transcript",
                    ));
                }
                if !req.diarization.as_ref().is_some_and(|d| d.enabled) {
                    return Err(ingest::invalid(
                        "a diarization job needs diarization.enabled",
                    ));
                }
                Ok(None)
            }
            _ => {
                let recogniser = self
                    .recogniser
                    .as_ref()
                    .ok_or_else(|| unsupported("speech recognition", "jobs.asr"))?;
                Ok(Some(recogniser.accept(&asr)?))
            }
        }
    }

    fn diar(
        &self,
        req: &pb::SubmitRequest,
        needs_centroids: bool,
    ) -> Result<Option<DiarAsk>, EngineError> {
        let Some(d) = req.diarization.as_ref().filter(|d| d.enabled) else {
            return Ok(None);
        };
        if !self.diarizer {
            return Err(unsupported("diarization", "jobs.diarize"));
        }
        Ok(Some(DiarAsk {
            opts: DiarOptions {
                return_centroids: d.return_centroids || needs_centroids,
                request_gender: d.request_gender,
            },
            report_centroids: d.return_centroids,
            detect_overlap: d.detect_overlap,
            overlap_min_duration_s: d.overlap_min_duration_s.unwrap_or(DEFAULT_OVERLAP_MIN_S),
        }))
    }
}

impl Stage for RequestStage {
    type In = pb::SubmitRequest;
    type Out = Planned;

    fn name(&self) -> StageName {
        StageName::Decode
    }

    async fn run(&self, ctx: &JobCtx, req: pb::SubmitRequest) -> Result<Planned, StageError> {
        let asr = self.asr(&req)?;
        let assembly = AssemblyPlan::from_request(req.assembly.as_ref())?;
        if assembly.assigned && self.recogniser.is_none() {
            return Err(unsupported("assigned assembly", "jobs.assembly.assigned"));
        }
        let diar = self.diar(&req, assembly.assigned && assembly.recheck.is_some())?;
        let source = req
            .source
            .as_ref()
            .ok_or_else(|| ingest::invalid("source is missing"))?;
        let ingest = self.ingest.as_ref().ok_or_else(ingest::unavailable)?;
        if req.return_waveform && !ingest.serves_waveform() {
            return Err(unsupported("a waveform", "result.waveform"));
        }
        // Recognition scans the speech while the decoder still writes; a job without it starts
        // no scan.
        let (tap, early) = match (&asr, &self.recogniser) {
            (Some(accepted), Some(recogniser)) => {
                let (tap, early) = recogniser.early_scan(ctx.cancel.clone(), accepted);
                (Some(tap), Some(early))
            }
            _ => (None, None),
        };
        let ask = IngestAsk {
            audio_stream_index: req.audio_stream_index,
            want_waveform: req.return_waveform,
            tap,
        };
        let got = ingest.ingest(ctx, source, ask).await?;
        let asr = asr.map(|a| a.with_scan(early.and_then(EarlyScan::started)));
        Ok(Planned {
            pcm: got.pcm,
            asr,
            diar,
            assembly,
            waveform: got.waveform,
            file_id: ctx.id.to_string(),
        })
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Mutex;

    use ot_engine_asr::testing::{FakeBackend, FakePcm, job_ctx, word_per_second};
    use ot_engine_asr::{
        AsrError, Descriptors, LanguageIdentifier, LanguageScore, PcmSource, WindowSpec,
    };
    use ot_engine_vad::VadError;
    use ot_engine_vad::testing::ScriptedVad;
    use tokio_util::sync::CancellationToken;

    use super::*;
    use crate::asr::{VadPool, VadSource};
    use crate::ingest::{BoxFuture, IngestAsk, Ingested};
    use crate::jobs::AsrPart;

    type Res = Result<(), Box<dyn std::error::Error>>;

    struct Speech;

    impl VadSource for Speech {
        fn load(&self) -> Result<Box<dyn ot_engine_vad::VadModel>, VadError> {
            Ok(Box::new(ScriptedVad::new(vec![0.9; 64])))
        }
    }

    struct English;

    impl LanguageIdentifier for English {
        fn detect(
            &self,
            _ctx: &JobCtx,
            _pcm: PcmSource<'_>,
            _probes: &[WindowSpec],
        ) -> Result<Vec<Vec<LanguageScore>>, AsrError> {
            Ok(vec![vec![]])
        }
    }

    /// An ingest that decodes nothing and records whether it was offered the spool hook, which
    /// it calls with a finished recording the way the real one calls it with a growing spool.
    #[derive(Default)]
    struct Recording {
        offered: Mutex<Option<bool>>,
    }

    impl Ingest for Recording {
        fn ingest<'a>(
            &'a self,
            _ctx: &'a JobCtx,
            _source: &'a pb::Source,
            ask: IngestAsk,
        ) -> BoxFuture<'a, Result<Ingested, EngineError>> {
            Box::pin(async move {
                let tap = ask.tap;
                *self
                    .offered
                    .lock()
                    .map_err(|e| EngineError::Internal(e.to_string()))? = Some(tap.is_some());
                let pcm = Arc::new(FakePcm::complete(vec![0.0; 16_000]));
                if let Some(tap) = tap {
                    tap(Arc::clone(&pcm) as Arc<dyn ot_engine_audio::spool::PcmRead>);
                }
                Ok(Ingested {
                    pcm,
                    waveform: BTreeMap::default(),
                })
            })
        }
    }

    fn stage(ingest: Arc<Recording>) -> Result<RequestStage, Box<dyn std::error::Error>> {
        let descriptor = Descriptors::embedded()?
            .by_engine_id("whisper-large-v3-turbo")?
            .clone();
        let whisper = Arc::new(FakeBackend::named(
            descriptor,
            Arc::new(word_per_second),
            8,
            std::time::Duration::ZERO,
        ));
        let vad = Arc::new(VadPool::new(Box::new(Speech), 1)?);
        let recogniser = Arc::new(Recogniser::new(whisper, Arc::new(English), vad));
        Ok(RequestStage::new(&JobParts {
            asr: Some(AsrPart {
                recogniser,
                provider: "test".into(),
                model: "test".into(),
                align: Arc::default(),
            }),
            ingest: Some(ingest),
            ..JobParts::default()
        }))
    }

    fn whisper_request() -> pb::SubmitRequest {
        pb::SubmitRequest {
            source: Some(pb::Source {
                location: Some(pb::source::Location::ScratchPath("/a.wav".into())),
            }),
            asr: Some(pb::AsrOptions {
                family: pb::AsrFamily::Whisper.into(),
                model: "whisper-large-v3-turbo".into(),
                on_unsupported: pb::OnUnsupported::Fail.into(),
                language: "en".into(),
                word_timestamps: true,
                ..Default::default()
            }),
            ..Default::default()
        }
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn a_recognition_job_starts_its_scan_with_the_decode() -> Res {
        let ingest = Arc::new(Recording::default());
        let stage = stage(Arc::clone(&ingest))?;
        let (ctx, _permit) = job_ctx(CancellationToken::new())?;
        let planned = stage.run(&ctx, whisper_request()).await?;
        assert_eq!(
            *ingest.offered.lock().map_err(|e| e.to_string())?,
            Some(true)
        );
        let scan = planned
            .asr
            .and_then(|a| a.scan)
            .ok_or("no scan was carried")?;
        // The scan never waits on a recogniser that does not read its windows.
        let scanned = scan.task.await??;
        assert!(scanned.frames.is_complete());
        Ok(())
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    async fn an_ingest_that_never_offers_its_spool_leaves_the_scan_to_recognition() -> Res {
        struct Silent(Recording);
        impl Ingest for Silent {
            fn ingest<'a>(
                &'a self,
                ctx: &'a JobCtx,
                source: &'a pb::Source,
                ask: IngestAsk,
            ) -> BoxFuture<'a, Result<Ingested, EngineError>> {
                // Takes the hook and drops it uncalled, as a source that was already decoded.
                drop(ask.tap);
                self.0.ingest(ctx, source, IngestAsk::default())
            }
        }
        let stage = {
            let mut s = stage(Arc::new(Recording::default()))?;
            s.ingest = Some(Arc::new(Silent(Recording::default())));
            s
        };
        let (ctx, _permit) = job_ctx(CancellationToken::new())?;
        let planned = stage.run(&ctx, whisper_request()).await?;
        assert!(planned.asr.ok_or("no asr")?.scan.is_none());
        Ok(())
    }
}
