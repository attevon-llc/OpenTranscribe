//! `Embed` as the gRPC service runs it: admission, then a small
//! pipeline of ingest and [`EmbedStage`].

use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::dag::Pipeline;
use ot_engine_core::metrics::{JobKind, JobKindLabels};
use ot_engine_core::{
    AudioSeconds, Class, EngineError, FairnessKey, JobCtx, JobId, JobSpec, Stage, StageError,
    StageName,
};
use ot_engine_diar::embed::WindowRule;
use ot_engine_diar::{
    EmbedDone, EmbedItemSpec, EmbedJob, EmbedStage, HostPcm, RunnerHandle, SpeakerGender,
};
use ot_engine_proto::v1 as pb;
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

use super::{Core, EmbedLimits, PipelineSizes, health};
use crate::ingest::{self, Ingest, IngestAsk};

/// Longest an `Embed` request may take, from admission to its reply.
pub(super) const EMBED_DEADLINE: Duration = Duration::from_secs(300);
/// Least audio an embed request is charged, so a request of empty windows still costs something.
const MIN_CHARGE_S: f64 = 0.1;

/// Where the audio of an embed request comes from.
pub enum EmbedAudio {
    /// Samples already in memory (`samples_f32le`, `samples_b64`).
    Samples(Arc<dyn HostPcm>),
    /// A recording the engine fetches and decodes.
    Source {
        /// Where to read it.
        source: pb::Source,
        /// The audio stream to decode.
        audio_stream_index: Option<u32>,
    },
}

impl std::fmt::Debug for EmbedAudio {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EmbedAudio").finish_non_exhaustive()
    }
}

/// What the embed pipeline consumes.
pub struct EmbedIn {
    /// The audio.
    pub audio: EmbedAudio,
    /// The items to embed.
    pub items: Vec<EmbedItemSpec>,
    /// Classify each item's gender too (the caller's gates apply).
    pub request_gender: bool,
}

impl std::fmt::Debug for EmbedIn {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EmbedIn")
            .field("items", &self.items.len())
            .field("request_gender", &self.request_gender)
            .finish_non_exhaustive()
    }
}

struct EmbedIngest {
    ingest: Option<Arc<dyn Ingest>>,
}

impl Stage for EmbedIngest {
    type In = EmbedIn;
    type Out = EmbedJob;

    fn name(&self) -> StageName {
        StageName::Decode
    }

    async fn run(&self, ctx: &JobCtx, input: EmbedIn) -> Result<EmbedJob, StageError> {
        let EmbedIn {
            audio,
            items,
            request_gender,
        } = input;
        let pcm: Arc<dyn HostPcm> = match audio {
            EmbedAudio::Samples(pcm) => pcm,
            EmbedAudio::Source {
                source,
                audio_stream_index,
            } => {
                let ingest = self.ingest.as_ref().ok_or_else(ingest::unavailable)?;
                let ask = IngestAsk {
                    audio_stream_index,
                    ..IngestAsk::default()
                };
                ingest.ingest(ctx, &source, ask).await?.pcm
            }
        };
        Ok(EmbedJob {
            pcm,
            items,
            request_gender,
        })
    }
}

/// How an [`Embedder`] cuts windows and what bounds it.
#[derive(Debug, Clone)]
pub struct EmbedSetup {
    /// The window rule.
    pub rule: WindowRule,
    /// Bounds of one request and one unit.
    pub limits: EmbedLimits,
    /// Pipeline capacities.
    pub sizes: PipelineSizes,
    /// The gender model, when one is loaded.
    pub gender: Option<SpeakerGender>,
}

/// Runs embed requests: one admission and one pipeline pass per request.
pub struct Embedder {
    core: Arc<Core>,
    pipeline: Pipeline<EmbedIn, EmbedDone>,
    rule: WindowRule,
    limits: EmbedLimits,
    serves_gender: bool,
}

impl std::fmt::Debug for Embedder {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Embedder")
            .field("serves_gender", &self.serves_gender)
            .finish_non_exhaustive()
    }
}

impl Embedder {
    pub(super) fn new(
        core: Arc<Core>,
        runner: &RunnerHandle,
        ingest: Option<Arc<dyn Ingest>>,
        setup: EmbedSetup,
    ) -> Self {
        let EmbedSetup {
            rule,
            limits,
            sizes,
            gender,
        } = setup;
        let serves_gender = gender.is_some();
        let mut stage = EmbedStage::new(
            runner.clone(),
            rule,
            limits.max_windows_per_unit,
            limits.max_windows_per_request,
        );
        if let Some(g) = gender {
            stage = stage.with_gender(g);
        }
        let pipeline = Pipeline::builder(
            Arc::clone(&core.metrics),
            EmbedIngest { ingest },
            sizes.ingest_workers,
            sizes.head,
        )
        .then(stage, sizes.embed_workers, sizes.decode_diar)
        .finish(sizes.diar_post);
        Self {
            core,
            pipeline,
            rule,
            limits,
            serves_gender,
        }
    }

    /// Whether a gender model is loaded, so `request_gender` is answered.
    #[must_use]
    pub const fn serves_gender(&self) -> bool {
        self.serves_gender
    }

    /// The most windows one request may name.
    #[must_use]
    pub const fn max_windows_per_request(&self) -> usize {
        self.limits.max_windows_per_request
    }

    /// The engine's readiness, for the status a failure maps to.
    #[must_use]
    pub fn state(&self) -> ot_engine_core::ReadyState {
        self.core.readiness.state()
    }

    /// The window rule results are produced with.
    #[must_use]
    pub const fn rule(&self) -> WindowRule {
        self.rule
    }

    /// What every reply reports as its provenance.
    #[must_use]
    pub fn provenance(&self) -> pb::Provenance {
        let mut p = self.core.provenance.clone();
        p.embed_window_rule = health::rule_name(self.rule).to_owned();
        p
    }

    /// Admits and runs one request. `declared_s` is the audio the windows cover, which admission
    /// charges.
    ///
    /// # Errors
    ///
    /// Admission refusals, the stage's errors, and [`EngineError::DeadlineExceeded`].
    pub async fn run(
        &self,
        class: Class,
        fairness: FairnessKey,
        input: EmbedIn,
        declared_s: f64,
    ) -> Result<EmbedDone, EngineError> {
        let spec = JobSpec {
            id: JobId(uuid::Uuid::new_v4()),
            file_ref: uuid::Uuid::nil(),
            class,
            fairness,
            declared_duration: Some(AudioSeconds(declared_s.max(MIN_CHARGE_S))),
            deadline: EMBED_DEADLINE,
            device_bytes: 0,
        };
        let permit = self.core.admission.try_admit(&spec)?;
        // Dropping this request (the client went away) cancels the work.
        let cancel = CancellationToken::new();
        let _cancel_on_drop = cancel.clone().drop_guard();
        let (ctx, _progress) = JobCtx::new(
            &spec,
            &permit,
            cancel.clone(),
            Instant::now() + EMBED_DEADLINE,
        );
        let started = Instant::now();
        let reply = self
            .pipeline
            .submit(ctx, input)
            .await
            .ok_or_else(|| EngineError::Unavailable("the embed pipeline is stopping".into()))?;
        let done = match tokio::time::timeout(EMBED_DEADLINE, reply).await {
            Err(_) => {
                cancel.cancel();
                return Err(EngineError::DeadlineExceeded);
            }
            Ok(Err(_)) => {
                return Err(EngineError::Internal(
                    "the embed pipeline dropped the reply".into(),
                ));
            }
            Ok(Ok(result)) => result?,
        };
        permit.mark_completed();
        let wall = started.elapsed().as_secs_f64();
        if wall > 0.0 {
            self.core
                .metrics
                .job_rtf
                .get_or_create(&JobKindLabels {
                    kind: JobKind::Embed,
                })
                .observe(declared_s / wall);
        }
        Ok(done)
    }
}
