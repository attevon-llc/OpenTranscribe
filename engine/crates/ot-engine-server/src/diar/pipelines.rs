//! The two pipelines over the model runner that are not `Embed`: the diarization-only job
//! pipeline `Jobs.Submit` runs, and the one behind `/diarize`.

use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::dag::Pipeline;
use ot_engine_core::job::StageTimings;
use ot_engine_core::{
    Class, EngineError, FairnessKey, JobCtx, JobId, JobSpec, Stage, StageError, StageName,
};
use ot_engine_diar::{
    DiarDone, DiarJob, DiarOptions, DiarizationStage, RunnerHandle, SpeakerGender,
};
use ot_engine_proto::v1 as pb;
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

use super::{Core, PipelineSizes};
use crate::grpc::convert::DEFAULT_DEADLINE;
use crate::ingest::{self, Ingest};
use crate::jobs::diar_only::{AssembleStage, JobCarry, RequestStage};

/// The pipeline `Jobs.Submit` runs for a diarization-only job.
pub(super) fn job_pipeline(
    core: &Core,
    runner: &RunnerHandle,
    ingest: Option<Arc<dyn Ingest>>,
    sizes: PipelineSizes,
    gender: Option<SpeakerGender>,
) -> Pipeline<pb::JobRequest, pb::JobResult> {
    Pipeline::builder(
        Arc::clone(&core.metrics),
        RequestStage::new(ingest),
        sizes.ingest_workers,
        sizes.head,
    )
    .then(
        diarization_stage::<JobCarry>(runner, core, gender),
        sizes.diar_workers,
        sizes.decode_diar,
    )
    .then(
        AssembleStage::new(core.provenance.clone()),
        sizes.ingest_workers.max(1),
        sizes.diar_post,
    )
    .finish(sizes.diar_post)
}

fn diarization_stage<X>(
    runner: &RunnerHandle,
    core: &Core,
    gender: Option<SpeakerGender>,
) -> DiarizationStage<X> {
    let stage = DiarizationStage::new(runner.clone(), Arc::clone(&core.metrics));
    match gender {
        Some(g) => stage.with_gender(g),
        None => stage,
    }
}

/// What `/diarize` asks of the pipeline.
pub struct CompatDiarIn {
    /// Where the media is.
    pub source: pb::Source,
    /// The caller's id, for the RTTM.
    pub file_id: String,
    /// Centroids and gender.
    pub opts: DiarOptions,
}

struct CompatIngest {
    ingest: Option<Arc<dyn Ingest>>,
}

impl Stage for CompatIngest {
    type In = CompatDiarIn;
    type Out = DiarJob<()>;

    fn name(&self) -> StageName {
        StageName::Decode
    }

    async fn run(&self, ctx: &JobCtx, req: CompatDiarIn) -> Result<DiarJob<()>, StageError> {
        let ingest = self.ingest.as_ref().ok_or_else(ingest::unavailable)?;
        let got = ingest.ingest(ctx, &req.source, None, false).await?;
        Ok(DiarJob {
            pcm: got.pcm,
            file_id: req.file_id,
            opts: req.opts,
            // The old client computes overlap itself from `segments`.
            detect_overlap: false,
            overlap_min_duration_s: 0.0,
            carry: (),
        })
    }
}

/// Runs `/diarize` requests: one admission and one pipeline pass per request.
pub struct Diarizer {
    core: Arc<Core>,
    pipeline: Pipeline<CompatDiarIn, DiarDone<()>>,
}

impl Diarizer {
    pub(super) fn new(
        core: Arc<Core>,
        runner: &RunnerHandle,
        ingest: Option<Arc<dyn Ingest>>,
        sizes: PipelineSizes,
        gender: Option<SpeakerGender>,
    ) -> Self {
        let pipeline = Pipeline::builder(
            Arc::clone(&core.metrics),
            CompatIngest { ingest },
            sizes.ingest_workers,
            sizes.head,
        )
        .then(
            diarization_stage::<()>(runner, &core, gender),
            sizes.diar_workers,
            sizes.decode_diar,
        )
        .finish(sizes.diar_post);
        Self { core, pipeline }
    }

    /// Admits and runs one request. The duration is not known until the decoder reports it, so
    /// admission charges `admission.unknown_duration_s` and the ingest corrects it.
    ///
    /// # Errors
    ///
    /// Admission refusals, the stages' errors, and [`EngineError::DeadlineExceeded`].
    pub async fn run(
        &self,
        class: Class,
        fairness: FairnessKey,
        input: CompatDiarIn,
    ) -> Result<(DiarDone<()>, StageTimings), EngineError> {
        let spec = JobSpec {
            id: JobId(uuid::Uuid::new_v4()),
            file_ref: uuid::Uuid::nil(),
            class,
            fairness,
            declared_duration: None,
            deadline: DEFAULT_DEADLINE,
            device_bytes: 0,
        };
        let permit = self.core.admission.try_admit(&spec)?;
        let cancel = CancellationToken::new();
        let _cancel_on_drop = cancel.clone().drop_guard();
        let (ctx, _progress) = JobCtx::new(
            &spec,
            &permit,
            cancel.clone(),
            Instant::now() + DEFAULT_DEADLINE,
        );
        let meter = Arc::clone(&ctx.meter);
        let reply = self.pipeline.submit(ctx, input).await.ok_or_else(|| {
            EngineError::Unavailable("the diarization pipeline is stopping".into())
        })?;
        let done = wait(reply, DEFAULT_DEADLINE, &cancel).await?;
        permit.mark_completed();
        Ok((done, meter.snapshot()))
    }
}

async fn wait<R>(
    reply: ot_engine_core::dag::ReplyRx<R>,
    deadline: Duration,
    cancel: &CancellationToken,
) -> Result<R, EngineError> {
    match tokio::time::timeout(deadline, reply).await {
        Err(_) => {
            cancel.cancel();
            Err(EngineError::DeadlineExceeded)
        }
        Ok(Err(_)) => Err(EngineError::Internal(
            "the pipeline dropped the reply".into(),
        )),
        Ok(Ok(result)) => result,
    }
}
