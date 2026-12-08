//! The batch target of the load generator: `Jobs.Submit` on a running engine.
//!
//! The same contract the Python client speaks (`engine/proto/ot_engine/v1/engine.proto`), over the
//! generated `ot-engine-proto` client with the internal secret as a bearer token. The generator
//! asks `Admin.Capacity` first and sends only what the engine advertises (versioning rule 2): a
//! mix that needs diarization against an engine without `jobs.diarize` is refused before any
//! load is made.

use std::time::Duration;

use ot_engine_proto::v1 as pb;
use prost::Message;
use tonic::service::interceptor::InterceptedService;
use tonic::transport::Channel;

use super::batch::{BatchJob, BatchTarget, Outcome};
use super::mix::{AsrFamily, BatchSpec, JobClass, SourceSpec};

/// How long the channel may take to connect.
const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
/// Longest one call may take; the run's own grace is what bounds a job, this bounds a hung
/// connection.
const CALL_TIMEOUT: Duration = Duration::from_secs(6 * 3600);
/// Words per second of each job's result are not needed; the engine may chunk a large result.
const MAX_RESULT_BYTES: usize = 512 * 1024 * 1024;

#[derive(Clone)]
struct Bearer(tonic::metadata::MetadataValue<tonic::metadata::Ascii>);

impl tonic::service::Interceptor for Bearer {
    fn call(&mut self, mut req: tonic::Request<()>) -> Result<tonic::Request<()>, tonic::Status> {
        req.metadata_mut().insert("authorization", self.0.clone());
        Ok(req)
    }
}

type Authed = InterceptedService<Channel, Bearer>;

/// Jobs submitted to one engine.
#[derive(Clone)]
pub struct GrpcTarget {
    channel: Authed,
    spec: BatchSpec,
    features: Vec<String>,
}

/// Never prints the channel: its interceptor holds the bearer secret.
impl std::fmt::Debug for GrpcTarget {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("GrpcTarget")
            .field("spec", &self.spec)
            .field("features", &self.features)
            .finish_non_exhaustive()
    }
}

impl GrpcTarget {
    /// Connects to `addr` (`host:port`) with `secret`, and checks the engine serves what `spec`
    /// asks for.
    ///
    /// # Errors
    ///
    /// A message when the engine cannot be reached, refuses the secret, or lacks a feature the
    /// mix needs.
    pub async fn connect(addr: &str, secret: &str, spec: &BatchSpec) -> Result<Self, String> {
        let value = format!("Bearer {}", secret.trim())
            .parse()
            .map_err(|_| "the internal secret is not valid in a header".to_owned())?;
        let channel = Channel::from_shared(format!("http://{addr}"))
            .map_err(|e| format!("grpc address `{addr}`: {e}"))?
            .connect_timeout(CONNECT_TIMEOUT)
            .timeout(CALL_TIMEOUT)
            .connect()
            .await
            .map_err(|e| format!("cannot connect to {addr}: {e}"))?;
        let channel = InterceptedService::new(channel, Bearer(value));
        let capacity = pb::admin_service_client::AdminServiceClient::new(channel.clone())
            .capacity(pb::CapacityRequest {})
            .await
            .map_err(|e| format!("Admin.Capacity: {}", e.message()))?
            .into_inner();
        let mut features = vec!["jobs.asr".to_owned()];
        if spec.diarize {
            features.push("jobs.diarize".to_owned());
        }
        if let Some(missing) = features.iter().find(|f| !capacity.features.contains(f)) {
            return Err(format!("the engine does not advertise `{missing}`"));
        }
        Ok(Self {
            channel,
            spec: spec.clone(),
            features,
        })
    }

    fn request(&self, job: &BatchJob) -> pb::SubmitRequest {
        let location = match &self.spec.source {
            SourceSpec::ScratchPath => {
                pb::source::Location::ScratchPath(job.recording.path.display().to_string())
            }
            SourceSpec::S3 { bucket, key_prefix } => pb::source::Location::S3(pb::S3Object {
                bucket: bucket.clone(),
                key: format!("{key_prefix}{}", job.recording.file_name),
                version_id: None,
            }),
        };
        let family = match self.spec.asr.family {
            AsrFamily::Auto => pb::AsrFamily::Auto,
            AsrFamily::Parakeet => pb::AsrFamily::Parakeet,
            AsrFamily::Whisper => pb::AsrFamily::Whisper,
        };
        let priority = match self.spec.class {
            JobClass::Interactive => pb::Priority::Interactive,
            JobClass::Bulk => pb::Priority::Bulk,
            JobClass::Backfill => pb::Priority::Backfill,
        };
        pb::SubmitRequest {
            job_id: job.job_id.clone(),
            file_ref: job.file_ref.clone(),
            source: Some(pb::Source {
                location: Some(location),
            }),
            declared_duration_s: job.recording.duration_s,
            asr: Some(pb::AsrOptions {
                family: family.into(),
                language: self.spec.asr.language.clone(),
                word_timestamps: true,
                // The engine refuses an unspecified policy; the backend sends reroute unless the
                // user picked the model.
                on_unsupported: pb::OnUnsupported::Reroute.into(),
                ..Default::default()
            }),
            diarization: Some(pb::DiarizationOptions {
                enabled: self.spec.diarize,
                ..Default::default()
            }),
            priority: priority.into(),
            fairness_key: job.fairness_key.to_vec(),
            required_features: self.features.clone(),
            ..Default::default()
        }
    }
}

/// `audio_duration_s` of the result, whole or reassembled from its chunks.
async fn read_result(
    stream: &mut tonic::Streaming<pb::SubmitResponse>,
) -> Result<Outcome, tonic::Status> {
    let mut chunks: Vec<u8> = Vec::new();
    while let Some(event) = stream.message().await? {
        match event.event.and_then(|e| e.kind) {
            Some(pb::job_event::Kind::Result(result)) => {
                return Ok(Outcome::Done {
                    audio_s: result.audio_duration_s,
                });
            }
            Some(pb::job_event::Kind::ResultChunk(chunk)) => {
                if chunks.len() + chunk.data.len() > MAX_RESULT_BYTES {
                    return Ok(Outcome::Failed(
                        "result larger than the generator reads".into(),
                    ));
                }
                chunks.extend_from_slice(&chunk.data);
                if chunk.last {
                    return Ok(match pb::JobResult::decode(chunks.as_slice()) {
                        Ok(result) => Outcome::Done {
                            audio_s: result.audio_duration_s,
                        },
                        Err(e) => Outcome::Failed(format!("undecodable chunked result: {e}")),
                    });
                }
            }
            Some(pb::job_event::Kind::Error(e)) => {
                return Ok(if e.code() == pb::ErrorCode::ResourceExhausted {
                    Outcome::Exhausted
                } else {
                    Outcome::Failed(format!("{:?}: {}", e.code(), e.message))
                });
            }
            Some(pb::job_event::Kind::Cancelled(_)) => {
                return Ok(Outcome::Failed("cancelled".into()));
            }
            _ => {}
        }
    }
    Ok(Outcome::Failed("the stream ended without a result".into()))
}

impl BatchTarget for GrpcTarget {
    async fn submit(&self, job: &BatchJob) -> Outcome {
        let mut client = pb::jobs_service_client::JobsServiceClient::new(self.channel.clone())
            .max_decoding_message_size(MAX_RESULT_BYTES);
        let mut stream = match client.submit(self.request(job)).await {
            Ok(response) => response.into_inner(),
            Err(status) if status.code() == tonic::Code::ResourceExhausted => {
                return Outcome::Exhausted;
            }
            Err(status) => {
                return Outcome::Failed(format!("{}: {}", status.code(), status.message()));
            }
        };
        match read_result(&mut stream).await {
            Ok(outcome) => outcome,
            Err(status) if status.code() == tonic::Code::ResourceExhausted => Outcome::Exhausted,
            Err(status) => Outcome::Failed(format!("{}: {}", status.code(), status.message())),
        }
    }

    async fn cancel(&self, job_id: &str) {
        let mut client = pb::jobs_service_client::JobsServiceClient::new(self.channel.clone());
        let _ = client
            .cancel(pb::CancelRequest {
                job_id: job_id.to_owned(),
            })
            .await;
    }
}
