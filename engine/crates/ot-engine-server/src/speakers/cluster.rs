//! The `Cluster` call: voiceprints clustered across files by complete linkage.
//!
//! Python keeps the tenancy, consent and cluster-record policy and sends one call per partition;
//! this module reads the client stream, checks it against the bounds, and hands the rows to
//! [`ot_cluster`] on the blocking pool. The call stores nothing and never logs a vector: its
//! only trace is a line of counters.
//!
//! Bounds: at most `MAX_VECTORS` rows per call, at most `MAX_COMPONENT` rows in one
//! connected component (the condensed f32 matrix of one is 2.1 GB), and `MAX_CONCURRENT` calls
//! at a time; a call over the last bound gets `RESOURCE_EXHAUSTED` with a retry delay. The
//! server-wide call timeout (`grpc::CALL_TIMEOUT`) bounds the whole call, and a client's
//! `grpc-timeout` may shorten it.
//! Docs: <https://docs.rs/tonic/0.14.9/tonic/struct.Streaming.html> (`message`),
//! <https://docs.rs/tokio/1.54.1/tokio/task/fn.spawn_blocking.html>.

use std::sync::Arc;
use std::time::{Duration, Instant};

use ot_cluster::gram::BlockedGram;
use ot_cluster::{ClusterError, Options, Reply, Request, cluster_complete};
use ot_engine_diar::types::EMBEDDING_DIM;
use ot_engine_proto::v1 as pb;
use tokio::sync::Semaphore;
use tonic::{Code, Status, Streaming};

use crate::grpc::status::status_with_reason;
use crate::state::Features;

/// The feature this call needs.
pub(crate) const FEATURES: [&str; 1] = ["speakers.cluster"];
/// Most rows one call may hold.
pub(crate) const MAX_VECTORS: usize = 1_000_000;
/// Largest connected component, in rows.
pub(crate) const MAX_COMPONENT: usize = 32_768;
/// Calls computing at once.
pub(crate) const MAX_CONCURRENT: usize = 2;
/// Longest an id may be, in bytes.
pub(crate) const MAX_ID_BYTES: usize = 16;
/// Retry delay of a call refused because every slot is busy.
const RETRY_AFTER: Duration = Duration::from_secs(1);
/// `pb::ClusterDiagnostics::backend` of the CPU pass.
const BACKEND: &str = "cpu";

/// Serves `Cluster`.
#[derive(Debug)]
pub(crate) struct ClusterService {
    slots: Arc<Semaphore>,
    features: Features,
    options: Options,
}

impl Default for ClusterService {
    fn default() -> Self {
        Self::new(Options {
            max_vectors: MAX_VECTORS,
            max_component: MAX_COMPONENT,
        })
    }
}

fn invalid(message: &str) -> Status {
    status_with_reason(
        Code::InvalidArgument,
        message,
        pb::ErrorReason::Unspecified,
        None,
    )
}

/// The status of a refused call. The messages of [`ClusterError`] name counts and row numbers,
/// never a value of a vector.
fn status_of(error: &ClusterError) -> Status {
    let code = match error {
        ClusterError::ZeroDim
        | ClusterError::VectorLength { .. }
        | ClusterError::Threshold
        | ClusterError::DuplicateId { .. } => Code::InvalidArgument,
        ClusterError::TooManyVectors { .. } | ClusterError::ComponentTooLarge { .. } => {
            Code::ResourceExhausted
        }
        ClusterError::MalformedDendrogram { .. } | ClusterError::Internal(_) => Code::Internal,
    };
    status_with_reason(code, &error.to_string(), pb::ErrorReason::Unspecified, None)
}

/// What the stream held.
struct Gathered {
    min_raw_cosine: f64,
    ids: Vec<Vec<u8>>,
    vectors: Vec<f32>,
}

fn reply(r: Reply, seconds: f64) -> pb::ClusterResponse {
    let count = |n: usize| u32::try_from(n).unwrap_or(u32::MAX);
    pb::ClusterResponse {
        labels: r.labels,
        clusters: r
            .clusters
            .into_iter()
            .map(|g| pb::ClusterGeometry {
                label: g.label,
                size: g.size,
                min_cosine: g.min_cosine,
                mean_cosine_to_centroid: g.mean_cosine_to_centroid,
            })
            .collect(),
        diagnostics: Some(pb::ClusterDiagnostics {
            vectors: count(r.diagnostics.vectors),
            components: count(r.diagnostics.components),
            largest_component: count(r.diagnostics.largest_component),
            band_pairs: r.diagnostics.band_pairs,
            backend: BACKEND.to_owned(),
            seconds,
        }),
        invalid_rows: r.invalid_rows.into_iter().map(count).collect(),
    }
}

impl ClusterService {
    /// A service with `options` as its bounds.
    #[must_use]
    pub(crate) fn new(options: Options) -> Self {
        // `FEATURES` names are in the contract, so this cannot fail; an empty set would refuse
        // every request that lists a feature, which is the safe direction.
        let features = Features::new(FEATURES).unwrap_or_default();
        Self {
            slots: Arc::new(Semaphore::new(MAX_CONCURRENT)),
            features,
            options,
        }
    }

    /// Reads `stream`, clusters its rows and answers.
    ///
    /// # Errors
    ///
    /// `INVALID_ARGUMENT` for a malformed stream or options, `FAILED_PRECONDITION` for a feature
    /// this engine does not serve, `RESOURCE_EXHAUSTED` over a bound or when every slot is busy.
    pub(crate) async fn run(
        &self,
        stream: &mut Streaming<pb::ClusterRequest>,
    ) -> Result<pb::ClusterResponse, Status> {
        let slot = Arc::clone(&self.slots).try_acquire_owned().map_err(|_| {
            status_with_reason(
                Code::ResourceExhausted,
                "every clustering slot is busy",
                pb::ErrorReason::QueueFull,
                Some(RETRY_AFTER),
            )
        })?;
        let input = self.gather(stream).await?;
        let limits = self.options;
        let started = Instant::now();
        let reply = tokio::task::spawn_blocking(move || {
            // The slot is held until the computation ends, even when the client has gone.
            let _slot = slot;
            let request = Request {
                ids: &input.ids,
                vectors: &input.vectors,
                dim: EMBEDDING_DIM,
                min_raw_cosine: input.min_raw_cosine,
            };
            cluster_complete(&request, &limits, &mut BlockedGram::default())
        })
        .await
        .map_err(|_| Status::internal("the clustering task failed"))?
        .map_err(|e| status_of(&e))?;
        let seconds = started.elapsed().as_secs_f64();
        tracing::info!(
            vectors = reply.diagnostics.vectors,
            invalid = reply.diagnostics.invalid,
            components = reply.diagnostics.components,
            largest_component = reply.diagnostics.largest_component,
            band_pairs = reply.diagnostics.band_pairs,
            clusters = reply.clusters.len(),
            seconds,
            "clustered speakers"
        );
        Ok(self::reply(reply, seconds))
    }

    fn check_options(&self, o: &pb::ClusterOptions) -> Result<(), Status> {
        self.features.require(&o.required_features)?;
        if o.dim as usize != EMBEDDING_DIM {
            return Err(invalid(&format!("dim must be {EMBEDDING_DIM}")));
        }
        if !o.min_raw_cosine.is_finite() || !(-1.0..=1.0).contains(&o.min_raw_cosine) {
            return Err(invalid(
                "min_raw_cosine must be a raw cosine in [-1, 1], not an OpenSearch score",
            ));
        }
        if o.priority() == pb::Priority::Unspecified {
            return Err(invalid("priority is unspecified"));
        }
        Ok(())
    }

    async fn gather(&self, stream: &mut Streaming<pb::ClusterRequest>) -> Result<Gathered, Status> {
        let mut options: Option<pb::ClusterOptions> = None;
        let mut ids: Vec<Vec<u8>> = Vec::new();
        let mut vectors: Vec<f32> = Vec::new();
        while let Some(chunk) = stream.message().await? {
            if options.is_none() {
                let first = chunk
                    .options
                    .ok_or_else(|| invalid("the first chunk carries the options"))?;
                self.check_options(&first)?;
                options = Some(first);
            }
            if chunk
                .ids
                .iter()
                .any(|id| id.is_empty() || id.len() > MAX_ID_BYTES)
            {
                return Err(invalid("every id is 1 to 16 bytes"));
            }
            if chunk.vectors_f32le.len() != chunk.ids.len() * EMBEDDING_DIM * 4 {
                return Err(invalid(
                    "vectors_f32le must hold ids.len() x dim f32 values",
                ));
            }
            if ids.len() + chunk.ids.len() > self.options.max_vectors {
                return Err(status_of(&ClusterError::TooManyVectors {
                    got: ids.len() + chunk.ids.len(),
                    max: self.options.max_vectors,
                }));
            }
            ids.extend(chunk.ids);
            // Non-finite values are allowed: the row is reported as invalid, not refused.
            vectors.extend(
                chunk
                    .vectors_f32le
                    .chunks_exact(4)
                    .map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])),
            );
        }
        let options = options.ok_or_else(|| invalid("the stream is empty"))?;
        Ok(Gathered {
            min_raw_cosine: options.min_raw_cosine,
            ids,
            vectors,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounds_map_to_resource_exhausted_and_bad_input_to_invalid_argument() {
        let over = ClusterError::ComponentTooLarge { size: 9, max: 8 };
        assert_eq!(status_of(&over).code(), Code::ResourceExhausted);
        let many = ClusterError::TooManyVectors { got: 2, max: 1 };
        assert_eq!(status_of(&many).code(), Code::ResourceExhausted);
        for e in [
            ClusterError::ZeroDim,
            ClusterError::Threshold,
            ClusterError::DuplicateId {
                first: 0,
                second: 1,
            },
        ] {
            assert_eq!(status_of(&e).code(), Code::InvalidArgument, "{e}");
        }
        assert_eq!(
            status_of(&ClusterError::Internal("x")).code(),
            Code::Internal
        );
    }

    #[test]
    fn options_name_the_field_that_is_wrong() {
        let service = ClusterService::default();
        let good = pb::ClusterOptions {
            dim: 256,
            min_raw_cosine: 0.75,
            priority: pb::Priority::Bulk.into(),
            required_features: vec!["speakers.cluster".into()],
        };
        assert!(service.check_options(&good).is_ok());
        let cases = [
            (
                pb::ClusterOptions {
                    dim: 128,
                    ..good.clone()
                },
                "dim",
            ),
            (
                pb::ClusterOptions {
                    min_raw_cosine: 1.5,
                    ..good.clone()
                },
                "min_raw_cosine",
            ),
            (
                pb::ClusterOptions {
                    min_raw_cosine: f64::NAN,
                    ..good.clone()
                },
                "min_raw_cosine",
            ),
            (
                pb::ClusterOptions {
                    priority: 0,
                    ..good.clone()
                },
                "priority",
            ),
        ];
        for (options, field) in cases {
            let status = service.check_options(&options).unwrap_err();
            assert_eq!(status.code(), Code::InvalidArgument);
            assert!(status.message().contains(field), "{}", status.message());
        }
        let unknown = pb::ClusterOptions {
            required_features: vec!["speakers.warp".into()],
            ..good
        };
        assert_eq!(
            service.check_options(&unknown).unwrap_err().code(),
            Code::FailedPrecondition
        );
    }
}
