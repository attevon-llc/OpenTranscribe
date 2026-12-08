//! `GetProfileCentroids` and `ValidateIndexVersion` over gRPC: the engine's side of the
//! voiceprint contract in `backend/app/internal_rpc/CLAUDE.md`.
//!
//! The live crate asks through [`ProfileControl`] in plain types; this turns them into the
//! generated messages (only this crate may name them) and the API's statuses into
//! [`ProfileError`]: `FAILED_PRECONDITION` is "voiceprints are not allowed for this session",
//! `PERMISSION_DENIED` a refused token, everything else (`UNAVAILABLE`, a deadline, a broken
//! stream) is retryable and never read as "no voiceprints". Each call carries a gRPC deadline.
//!
//! Docs: <https://docs.rs/tonic/0.14.9/tonic/struct.Request.html#method.set_timeout> (the
//! `grpc-timeout` header), <https://docs.rs/tonic/0.14.9/tonic/struct.Streaming.html>.

use std::sync::Arc;
use std::time::Duration;

use async_trait::async_trait;
use futures_util::StreamExt;
use ot_engine_config::{LiveRetryConfig, LiveVoiceprintConfig};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::control::RetryPolicy;
use ot_engine_live::parts::IdentityMatcher;
use ot_engine_live::voiceprint::device::DevicePlacement;
use ot_engine_live::voiceprint::source::{
    Bands, ChunkStream, IndexValidity, ModelPin, ProfileChunk, ProfileControl, ProfileError,
    ProfileRow,
};
use ot_engine_live::voiceprint::store::{IndexStore, StoreLimits};
use ot_engine_live::voiceprint::sync::IndexSync;
use ot_engine_live::voiceprint::{VoiceprintMatcher, VoiceprintSettings};
use ot_engine_proto::v1 as pb;
use uuid::Uuid;

use crate::live::TonicLiveControl;

/// The embedding model of `speakers_v5`, the space the live index and the batch matcher share
/// (`SPEAKER_EMBEDDING_MODEL` in `backend/app/core/embedding_models.py`, held equal to the
/// models manifest by `test_speaker_model_pin_matches_manifest.py`).
pub(crate) const SPEAKER_EMBEDDING_MODEL: &str = "pyannote/wespeaker-voxceleb-resnet34-LM";
/// The vector math of the rows Python sends: the stored vectors, as 32-bit floats.
const ROW_MATH: &str = "fp32";
/// Bound on `ValidateIndexVersion` and on a one-profile fetch.
const SMALL_CALL: Duration = Duration::from_secs(5);
/// Bound on streaming a whole scope.
const WHOLE_SCOPE: Duration = Duration::from_secs(60);

/// The matcher's bounds from `[live.voiceprint]`, and where its indexes keep device copies
/// ([`crate::live_voiceprint_device::placement`]).
fn settings(
    cfg: &LiveVoiceprintConfig,
    model: ModelPin,
    device: Option<DevicePlacement>,
) -> VoiceprintSettings {
    let retry = |r: &LiveRetryConfig| RetryPolicy {
        timeout: Duration::from_millis(r.timeout_ms),
        attempts: r.attempts,
        backoff: Duration::from_millis(r.backoff_ms),
    };
    let mib = usize::try_from(cfg.index_memory_mb).unwrap_or(usize::MAX >> 20);
    VoiceprintSettings {
        model,
        store: StoreLimits {
            cap_bytes: mib.saturating_mul(1 << 20),
            max_indexes: cfg.max_indexes as usize,
            delete_log: cfg.delete_log as usize,
        },
        max_profiles: cfg.max_profiles_per_index as usize,
        revalidate: Duration::from_secs(cfg.revalidate_s),
        call: retry(&cfg.call),
        load: retry(&cfg.load),
        chunk_timeout: Duration::from_millis(cfg.chunk_timeout_ms),
        device,
    }
}

/// Builds the voiceprint index sync and the matcher that reads it, over `control`, bounded by
/// `[live.voiceprint]`, its indexes keeping device copies as `device` says. `None` (with the reason logged) when the matcher's thread cannot start
/// or there is no runtime.
pub(crate) fn mount(
    control: &Arc<TonicLiveControl>,
    cfg: &LiveVoiceprintConfig,
    model: ModelPin,
    device: Option<DevicePlacement>,
    metrics: &Arc<EngineMetrics>,
) -> Option<(Arc<IndexSync>, Arc<dyn IdentityMatcher>)> {
    let settings = settings(cfg, model, device);
    let store = IndexStore::new(settings.store, Arc::clone(metrics));
    let sync = IndexSync::new(
        store,
        Arc::clone(control) as Arc<dyn ProfileControl>,
        settings,
        Arc::clone(metrics),
    );
    let handle = tokio::runtime::Handle::try_current()
        .inspect_err(|e| tracing::error!(error = %e, "live speaker identification is off"))
        .ok()?;
    VoiceprintMatcher::new(Arc::clone(&sync), Arc::clone(metrics), handle)
        .inspect_err(|e| tracing::error!(error = %e, "live speaker identification is off"))
        .ok()
        .map(|matcher| (sync, Arc::new(matcher) as Arc<dyn IdentityMatcher>))
}

/// The embedding space this engine's diarization embeds in, from the loaded model.
pub(crate) fn speaker_model(model_revision: &str) -> ModelPin {
    ModelPin {
        embedding_model: SPEAKER_EMBEDDING_MODEL.to_owned(),
        model_revision: model_revision.to_owned(),
        math: ROW_MATH.to_owned(),
    }
}

fn profile_error(status: &tonic::Status) -> ProfileError {
    match status.code() {
        tonic::Code::FailedPrecondition => ProfileError::NotAllowed,
        tonic::Code::PermissionDenied | tonic::Code::Unauthenticated | tonic::Code::NotFound => {
            ProfileError::Refused(status.message().to_owned())
        }
        _ => ProfileError::Unavailable(status.to_string()),
    }
}

fn uuid_of(bytes: &[u8]) -> Result<Uuid, ProfileError> {
    Uuid::from_slice(bytes).map_err(|_| {
        ProfileError::Unavailable("the API sent a profile id that is not 16 bytes".into())
    })
}

fn bands_of(b: &pb::LiveBands) -> Bands {
    Bands {
        high: b.high,
        medium: b.medium,
        margin: b.margin,
        hysteresis: b.hysteresis,
        hold_ticks: b.hold_ticks,
        min_evidence_s: b.min_evidence_s,
    }
}

fn chunk_of(c: pb::GetProfileCentroidsResponse) -> Result<ProfileChunk, ProfileError> {
    let rows = c
        .rows
        .into_iter()
        .map(|r| {
            Ok(ProfileRow {
                uuid: uuid_of(&r.profile_uuid)?,
                version: r.version,
                vector_f32le: r.vector_f32le,
            })
        })
        .collect::<Result<_, ProfileError>>()?;
    let not_visible = c
        .not_visible
        .iter()
        .map(|u| uuid_of(u))
        .collect::<Result<_, _>>()?;
    Ok(ProfileChunk {
        scope_key: c.scope_key,
        scope_version: c.scope_version,
        model: ModelPin {
            embedding_model: c.embedding_model,
            model_revision: c.model_revision,
            math: c.math,
        },
        bands: c.bands.as_ref().map(bands_of),
        rows,
        not_visible,
        last: c.last,
    })
}

#[async_trait]
impl ProfileControl for TonicLiveControl {
    async fn profile_centroids(
        &self,
        session_token: &str,
        only: &[Uuid],
    ) -> Result<ChunkStream, ProfileError> {
        let mut req = self.request(pb::GetProfileCentroidsRequest {
            session_token: session_token.to_owned(),
            profile_uuids: only.iter().map(|u| u.as_bytes().to_vec()).collect(),
        });
        req.set_timeout(if only.is_empty() {
            WHOLE_SCOPE
        } else {
            SMALL_CALL
        });
        let stream = self
            .client()
            .get_profile_centroids(req)
            .await
            .map_err(|s| profile_error(&s))?
            .into_inner();
        Ok(Box::pin(stream.map(|item| match item {
            Ok(chunk) => chunk_of(chunk),
            Err(status) => Err(profile_error(&status)),
        })))
    }

    async fn validate_index(
        &self,
        session_token: &str,
        scope_version: &[u8],
    ) -> Result<IndexValidity, ProfileError> {
        let mut req = self.request(pb::ValidateIndexVersionRequest {
            session_token: session_token.to_owned(),
            scope_version: scope_version.to_vec(),
        });
        req.set_timeout(SMALL_CALL);
        let reply = self
            .client()
            .validate_index_version(req)
            .await
            .map_err(|s| profile_error(&s))?
            .into_inner();
        Ok(IndexValidity {
            current: reply.current,
            voiceprints_allowed: reply.voiceprints_allowed,
        })
    }
}

#[cfg(test)]
mod tests {
    use std::pin::Pin;
    use std::sync::{Arc, Mutex};

    use futures_util::Stream;
    use tokio::net::TcpListener;
    use tonic::transport::Server;
    use tonic::transport::server::TcpIncoming;
    use tonic::{Request, Response, Status};

    use crate::secret::Secret;

    use super::*;

    #[test]
    fn the_shipped_voiceprint_bounds_are_the_matchers_coded_defaults() {
        use ot_engine_config::{LoadInputs, MapEnv};
        let cfg = ot_engine_config::load(&LoadInputs {
            operator_file: None,
            env: &MapEnv::default(),
            gpu: None,
        })
        .unwrap()
        .config
        .live
        .voiceprint;
        let model = speaker_model("r1");
        assert_eq!(cfg.device_index_above_profiles, 0, "host index until T10");
        assert_eq!(
            settings(&cfg, model.clone(), None),
            VoiceprintSettings::new(model)
        );
    }

    #[test]
    fn every_voiceprint_bound_comes_from_the_config() {
        let cfg = LiveVoiceprintConfig {
            index_memory_mb: 3,
            max_indexes: 4,
            delete_log: 5,
            max_profiles_per_index: 6,
            revalidate_s: 7,
            chunk_timeout_ms: 8,
            device_index_above_profiles: 0,
            call: LiveRetryConfig {
                timeout_ms: 9,
                attempts: 10,
                backoff_ms: 11,
            },
            load: LiveRetryConfig {
                timeout_ms: 12,
                attempts: 13,
                backoff_ms: 14,
            },
        };
        let s = settings(&cfg, speaker_model("r1"), None);
        assert_eq!(
            s.store,
            StoreLimits {
                cap_bytes: 3 << 20,
                max_indexes: 4,
                delete_log: 5,
            }
        );
        assert_eq!(s.max_profiles, 6);
        assert_eq!(s.revalidate, Duration::from_secs(7));
        assert_eq!(s.chunk_timeout, Duration::from_millis(8));
        assert_eq!(
            (s.call.timeout, s.call.attempts, s.call.backoff),
            (Duration::from_millis(9), 10, Duration::from_millis(11))
        );
        assert_eq!(
            (s.load.timeout, s.load.attempts, s.load.backoff),
            (Duration::from_millis(12), 13, Duration::from_millis(14))
        );
    }

    /// What one call carried: the authorization and engine-name headers, the token, the asked
    /// profile ids.
    type Seen = (String, String, String, Vec<Vec<u8>>);

    /// What the fake API saw and what it answers.
    #[derive(Default)]
    struct Fake {
        seen: Mutex<Vec<Seen>>,
        status: Mutex<Option<tonic::Code>>,
        chunks: Mutex<Vec<pb::GetProfileCentroidsResponse>>,
    }

    /// The service the server runs: the shared state behind a local type (orphan rule).
    struct FakeApi(Arc<Fake>);

    type Centroids =
        Pin<Box<dyn Stream<Item = Result<pb::GetProfileCentroidsResponse, Status>> + Send>>;

    #[tonic::async_trait]
    impl pb::live_control_service_server::LiveControlService for FakeApi {
        type GetProfileCentroidsStream = Centroids;

        async fn heartbeat(
            &self,
            _: Request<pb::HeartbeatRequest>,
        ) -> Result<Response<pb::HeartbeatResponse>, Status> {
            Err(Status::unimplemented("not under test"))
        }

        async fn get_profile_centroids(
            &self,
            req: Request<pb::GetProfileCentroidsRequest>,
        ) -> Result<Response<Self::GetProfileCentroidsStream>, Status> {
            let header = |name: &str| {
                req.metadata()
                    .get(name)
                    .and_then(|v| v.to_str().ok())
                    .unwrap_or_default()
                    .to_owned()
            };
            let (auth, engine) = (header("authorization"), header("ot-engine-name"));
            let body = req.into_inner();
            self.0.seen.lock().unwrap().push((
                auth,
                engine,
                body.session_token,
                body.profile_uuids,
            ));
            if let Some(code) = *self.0.status.lock().unwrap() {
                return Err(Status::new(code, "no"));
            }
            let chunks: Vec<_> = self
                .0
                .chunks
                .lock()
                .unwrap()
                .iter()
                .cloned()
                .map(Ok)
                .collect();
            Ok(Response::new(Box::pin(futures_util::stream::iter(chunks))))
        }

        async fn validate_index_version(
            &self,
            req: Request<pb::ValidateIndexVersionRequest>,
        ) -> Result<Response<pb::ValidateIndexVersionResponse>, Status> {
            let current = req.into_inner().scope_version == vec![7; 16];
            Ok(Response::new(pb::ValidateIndexVersionResponse {
                current,
                voiceprints_allowed: true,
            }))
        }

        async fn checkpoint(
            &self,
            _: Request<pb::CheckpointRequest>,
        ) -> Result<Response<pb::CheckpointResponse>, Status> {
            Err(Status::unimplemented("not under test"))
        }

        async fn session_ended(
            &self,
            _: Request<pb::SessionEndedRequest>,
        ) -> Result<Response<pb::SessionEndedResponse>, Status> {
            Err(Status::unimplemented("not under test"))
        }
    }

    fn chunk(rows: Vec<pb::ProfileRow>, last: bool) -> pb::GetProfileCentroidsResponse {
        pb::GetProfileCentroidsResponse {
            scope_key: "owner:-".to_owned(),
            scope_version: vec![7; 16],
            embedding_model: "m".to_owned(),
            model_revision: "r".to_owned(),
            math: "fp32".to_owned(),
            bands: Some(pb::LiveBands {
                high: 0.8,
                medium: 0.6,
                margin: 0.1,
                hysteresis: 0.05,
                hold_ticks: 3,
                min_evidence_s: 1.0,
            }),
            rows,
            not_visible: vec![Uuid::from_u128(9).as_bytes().to_vec()],
            last,
        }
    }

    async fn serve(fake: Arc<Fake>) -> TonicLiveControl {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let incoming = TcpIncoming::from(listener);
        tokio::spawn(
            Server::builder()
                .add_service(
                    pb::live_control_service_server::LiveControlServiceServer::new(FakeApi(fake)),
                )
                .serve_with_incoming(incoming),
        );
        TonicLiveControl::new(&url, &Secret::from_bytes(b"s3cret").unwrap(), "ot-engine-b").unwrap()
    }

    #[tokio::test]
    async fn the_centroid_stream_carries_the_secret_the_token_and_the_asked_ids_and_maps_every_field()
     {
        let fake = Arc::new(Fake::default());
        let vector: Vec<u8> = (0..256_u32)
            .flat_map(|_| 0.0625_f32.to_le_bytes())
            .collect();
        *fake.chunks.lock().unwrap() = vec![
            chunk(
                vec![pb::ProfileRow {
                    profile_uuid: Uuid::from_u128(1).as_bytes().to_vec(),
                    version: 42,
                    vector_f32le: vector.clone(),
                }],
                false,
            ),
            chunk(Vec::new(), true),
        ];
        let control = serve(Arc::clone(&fake)).await;

        let asked = [Uuid::from_u128(1)];
        let mut stream = control.profile_centroids("tok", &asked).await.unwrap();
        let first = stream.next().await.unwrap().unwrap();
        let last = stream.next().await.unwrap().unwrap();
        assert!(stream.next().await.is_none());

        assert_eq!(first.scope_key, "owner:-");
        assert_eq!(first.scope_version, vec![7; 16]);
        assert_eq!(first.model.model_revision, "r");
        assert_eq!(first.bands.unwrap().hold_ticks, 3);
        assert_eq!(first.rows[0].uuid, Uuid::from_u128(1));
        assert_eq!(first.rows[0].version, 42);
        assert_eq!(first.rows[0].vector_f32le, vector);
        assert_eq!(first.not_visible, [Uuid::from_u128(9)]);
        assert!(!first.last && last.last);

        let seen = fake.seen.lock().unwrap();
        assert_eq!(seen[0].2, "tok");
        assert!(seen[0].0.starts_with("Bearer "), "{}", seen[0].0);
        // The API checks the token's `eng` against the engine making the call.
        assert_eq!(seen[0].1, "ot-engine-b");
        assert_eq!(seen[0].3, vec![Uuid::from_u128(1).as_bytes().to_vec()]);
    }

    #[tokio::test]
    async fn the_apis_statuses_become_the_engines_errors() {
        let fake = Arc::new(Fake::default());
        let control = serve(Arc::clone(&fake)).await;
        for (code, want) in [
            (tonic::Code::FailedPrecondition, ProfileError::NotAllowed),
            (
                tonic::Code::PermissionDenied,
                ProfileError::Refused("no".to_owned()),
            ),
        ] {
            *fake.status.lock().unwrap() = Some(code);
            let err = control.profile_centroids("t", &[]).await.err().unwrap();
            assert_eq!(err, want);
        }
        *fake.status.lock().unwrap() = Some(tonic::Code::Unavailable);
        let err = control.profile_centroids("t", &[]).await.err().unwrap();
        assert!(matches!(err, ProfileError::Unavailable(_)), "{err:?}");
    }

    #[tokio::test]
    async fn a_profile_id_that_is_not_sixteen_bytes_is_an_unavailable_answer_not_a_row() {
        let fake = Arc::new(Fake::default());
        *fake.chunks.lock().unwrap() = vec![chunk(
            vec![pb::ProfileRow {
                profile_uuid: vec![1, 2, 3],
                version: 1,
                vector_f32le: Vec::new(),
            }],
            true,
        )];
        let control = serve(fake).await;
        let mut stream = control.profile_centroids("t", &[]).await.unwrap();
        let err = stream.next().await.unwrap().unwrap_err();
        assert!(matches!(err, ProfileError::Unavailable(_)));
    }

    #[tokio::test]
    async fn validate_index_version_compares_the_version_the_engine_holds() {
        let control = serve(Arc::new(Fake::default())).await;
        let current = control.validate_index("t", &[7; 16]).await.unwrap();
        let stale = control.validate_index("t", &[8; 16]).await.unwrap();
        assert!(current.current && current.voiceprints_allowed);
        assert!(!stale.current);
    }
}
