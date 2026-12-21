//! Live sessions on this engine: the `/v1/live` route, the parts sessions
//! are built from, the `LiveControl` client, and the background work (revocations, key reload,
//! idle-slot sweep).
//!
//! The route is mounted only when `[live]` configures a slot. A key directory that cannot be
//! read leaves live off with an error in the log; batch serving is unaffected. The route is not
//! behind the internal secret: the browser reaches it through the same-origin proxy and is
//! authenticated by its live token.
//!
//! Docs: <https://docs.rs/tonic/0.14.9/tonic/transport/struct.Endpoint.html> (`connect_lazy`,
//! `connect_timeout`, `timeout`), <https://docs.rs/redis/1.8.4/redis/struct.Client.html>,
//! <https://docs.rs/tokio/1.54.1/tokio/signal/unix/fn.signal.html> (SIGHUP).

use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant};

use async_trait::async_trait;
use ot_engine_audio::source::{S3Config, s3_store};
use ot_engine_config::{EngineConfig, LiveConfig, LiveStreamingSet};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::auth::{JtiStore, KeySet, RedisJtiStore};
use ot_engine_live::control::{
    CHECKPOINT_RETRY, Checkpoint, ControlError, LiveControl, SessionEnd,
};
use ot_engine_live::parts::{IdentityMatcher, LiveDiarizer, LiveParts};
use ot_engine_live::persist::{ArchiveSettings, LiveArchive};
use ot_engine_live::protocol::LiveEngineKind;
use ot_engine_live::revoke::{self, Revocations};
use ot_engine_live::segments::FinalSegment;
use ot_engine_live::service::{LiveService, LiveSettings};
use ot_engine_live::slots::SlotTable;
use ot_engine_live::voiceprint::source::ModelPin;
use ot_engine_live::voiceprint::sync::IndexSync;
use ot_engine_proto::v1 as pb;
use tokio_util::sync::CancellationToken;
use tokio_util::task::TaskTracker;
use tonic::transport::{Channel, Endpoint};

use ot_engine_gpu::Governor;
use ot_engine_gpu::sched::BatchYield;
use ot_engine_live::service::SessionAdmission;

use crate::gpu_glue::CardLedger;
use crate::live_asr::LiveAsrDeps;
use crate::live_cap::{CardCap, slot_counts};
use crate::secret::Secret;

/// How often the key directory is re-read (also on SIGHUP).
const KEY_RELOAD: Duration = Duration::from_secs(60);
/// How often idle slots are swept and the slot gauges refreshed.
const SWEEP: Duration = Duration::from_secs(1);
/// Bound on one Redis call at the handshake.
const REDIS_TIMEOUT: Duration = Duration::from_secs(2);
/// Bound on connecting to the API's `LiveControl`.
const CONTROL_CONNECT: Duration = Duration::from_secs(2);

/// The speaker parts: the online diarizer ([`crate::live_diar`]) and the voiceprint matcher.
/// Both exist only while the diarization models are loaded.
struct Speakers {
    diar: Option<Arc<dyn LiveDiarizer>>,
    ident: Option<Arc<dyn IdentityMatcher>>,
}

/// The parts this engine builds sessions from. Each live part is added here: the ASR
/// engines ([`crate::live_asr`]), the diarizer, the matcher. The
/// archive is mounted only when `[live.archive]` names a store; without one, or when the store
/// cannot be built, sessions run with no archive and `SessionEnded` says so.
fn parts(config: &EngineConfig, asr: LiveAsrDeps<'_>, speakers: Speakers) -> LiveParts {
    LiveParts {
        asr: crate::live_asr::engines(config, asr),
        diar: speakers.diar,
        ident: speakers.ident,
        archive: archive(config),
    }
}

fn archive(config: &EngineConfig) -> Option<Arc<dyn ot_engine_live::parts::Archive>> {
    let a = &config.live.archive;
    if !a.enabled() {
        return None;
    }
    let s3 = S3Config {
        endpoint: a.endpoint.clone(),
        bucket: a.bucket.clone(),
        region: a.region.clone(),
        access_key_file: a.access_key_file.clone().into(),
        secret_key_file: a.secret_key_file.clone().into(),
        allow_http: a.allow_http,
        connect_timeout: CONTROL_CONNECT,
        request_timeout: Duration::from_secs(a.request_timeout_s),
        max_retries: a.max_retries as usize,
    };
    match s3_store(&s3) {
        Ok(store) => Some(Arc::new(LiveArchive::new(
            store,
            ArchiveSettings::from_seconds(
                a.segment_s,
                a.max_pending_s,
                a.segment_retries,
                a.delayed_after_s,
                Duration::from_secs(config.shutdown.drain_s),
            ),
        ))),
        Err(e) => {
            tracing::error!(error = %e, "live archive is off: the store cannot be built");
            None
        }
    }
}

/// Live, when configured: the service and its router.
pub(crate) struct LiveMount {
    pub(crate) svc: Arc<LiveService>,
    pub(crate) router: axum::Router,
    redis: redis::Client,
    cap: Option<Arc<CardCap>>,
    /// Keeps the voiceprint indexes true to the API; `None` when no diarization model is loaded
    /// (without its embedding space there is nothing to match against).
    voiceprints: Option<Arc<IndexSync>>,
    /// The streaming engine's sets, when it runs: they grow when the model library installs one.
    streaming: Option<crate::live_stream::StreamingSets>,
}

/// What a live mount reads from the rest of the server.
pub(crate) struct LiveDeps<'a> {
    /// The card and its VRAM governor, when the engine has one.
    pub(crate) card: Option<&'a CardLedger>,
    /// Where every live window's job is admitted.
    pub(crate) admission: &'a ot_engine_core::Admission,
    /// The loaded recognisers the ASR engines re-decode on.
    pub(crate) sources: &'a [crate::live_asr::LiveAsrSource],
    /// The `jti` store a registration supplied ([`crate::routes::Components::live_jti`]); `None`
    /// is Redis at `live.redis_url`.
    pub(crate) jti: Option<Arc<dyn JtiStore>>,
    /// The embedding space the loaded diarization model embeds speakers in; `None` leaves live
    /// sessions without speaker identification.
    pub(crate) speaker_model: Option<ModelPin>,
    /// The runner of the loaded diarization models; `None` leaves live sessions without
    /// speakers (and so without speaker identification).
    pub(crate) diar_runner: Option<ot_engine_diar::RunnerHandle>,
}

/// Builds the live service from `[live]`; `None` when no slot is configured or it cannot start.
pub(crate) fn mount(
    config: &EngineConfig,
    metrics: &Arc<EngineMetrics>,
    secret: &Secret,
    deps: LiveDeps<'_>,
) -> Option<LiveMount> {
    if !config.live.enabled() {
        return None;
    }
    let governor = deps.card.map(|c| Arc::clone(&c.governor));
    match build(config, metrics, secret, deps) {
        Ok(m) => Some(m),
        Err(e) => {
            tracing::error!(error = %e, "live sessions are off");
            // No session will use the live reserve: batch work gets it back.
            if let Some(g) = governor {
                g.set_live_reserve(0);
            }
            None
        }
    }
}

fn build(
    config: &EngineConfig,
    metrics: &Arc<EngineMetrics>,
    secret: &Secret,
    deps: LiveDeps<'_>,
) -> Result<LiveMount, String> {
    let LiveDeps {
        card,
        admission,
        sources,
        jti,
        speaker_model,
        diar_runner,
    } = deps;
    let cfg = &config.live;
    // The control loop needs a card's gate; without one batch work never shares a device.
    let aimd = match card {
        Some(_) => crate::live_cap::control(cfg)?,
        None => None,
    };
    let asr = LiveAsrDeps {
        admission,
        sources,
        metrics,
        #[cfg(feature = "parakeet")]
        registry: card.map(|c| &c.registry),
        control: aimd.as_ref(),
    };
    let keys = KeySet::load(Path::new(&cfg.keys_dir)).map_err(|e| e.to_string())?;
    let redis = redis_client(cfg)?;
    let control = Arc::new(TonicLiveControl::new(
        &cfg.control_url,
        secret,
        &cfg.engine_name,
    )?);
    let voiceprints = speaker_model.and_then(|model| {
        let device = crate::live_voiceprint_device::placement(config, card, metrics);
        crate::live_voiceprint::mount(&control, &cfg.voiceprint, model, device, metrics)
    });
    let idle = Duration::from_millis(cfg.max_session_idle_ms);
    let parts = parts(
        config,
        asr,
        Speakers {
            diar: diar_runner.and_then(|runner| {
                crate::live_diar::diarizer(&cfg.diar, runner, admission, metrics)
            }),
            ident: voiceprints.as_ref().map(|(_, matcher)| Arc::clone(matcher)),
        },
    );
    let streaming = parts.asr.iter().find_map(|a| {
        a.as_any()
            .and_then(|any| any.downcast_ref::<crate::live_stream::StreamingSets>())
            .cloned()
    });
    let counts = slot_counts(cfg, streaming.is_some());
    let slots = SlotTable::new(counts, idle);
    // A kind whose model has no room now offers no slot, so the API places the session on the
    // offline model (re-decode) instead of making it wait for room.
    for asr in &parts.asr {
        let asr = Arc::clone(asr);
        slots.gate(asr.kind(), move || asr.has_room());
    }
    let cap = card.map(|c| {
        // The card opened with the configured reserve; the slots served may be fewer.
        c.governor
            .set_live_reserve(crate::live_cap::reserve_bytes(cfg, &counts));
        let governor: Arc<dyn Governor> = c.governor.clone();
        let batch: Arc<dyn BatchYield> = Arc::new(c.registry.clone());
        let cap = CardCap::new(cfg, &counts, &governor, Some(batch));
        Arc::new(match &aimd {
            Some(a) => cap.with_control(Arc::clone(a), config, metrics),
            None => cap,
        })
    });
    let svc = Arc::new(LiveService {
        settings: LiveSettings::new(
            &cfg.engine_name,
            cfg.allowed_origins.clone(),
            cfg.ring_s,
            idle,
        ),
        keys: Arc::new(keys),
        jti: jti.unwrap_or_else(|| Arc::new(RedisJtiStore::new(redis.clone(), REDIS_TIMEOUT))),
        slots,
        admission: cap
            .as_ref()
            .map(|c| Arc::clone(c) as Arc<dyn SessionAdmission>),
        parts,
        control: control as Arc<dyn LiveControl>,
        revocations: Revocations::default(),
        metrics: Arc::clone(metrics),
        shutdown: CancellationToken::new(),
        // `Bound::run` drains on this tracker: sessions and their end reports run on it.
        tasks: TaskTracker::new(),
    });
    svc.publish_slots();
    Ok(LiveMount {
        router: ot_engine_live::ws::router(Arc::clone(&svc)),
        svc,
        redis,
        cap,
        voiceprints: voiceprints.map(|(sync, _)| sync),
        streaming,
    })
}

pub(crate) fn redis_client(cfg: &LiveConfig) -> Result<redis::Client, String> {
    let mut info = redis::IntoConnectionInfo::into_connection_info(cfg.redis_url.as_str())
        .map_err(|e| format!("live.redis_url: {e}"))?;
    if !cfg.redis_password_file.is_empty() {
        let pw = std::fs::read_to_string(&cfg.redis_password_file)
            .map_err(|e| format!("live.redis_password_file: {e}"))?;
        let settings = info.redis_settings().clone().set_password(pw.trim());
        info = info.set_redis_settings(settings);
    }
    redis::Client::open(info).map_err(|e| e.to_string())
}

/// The feature advertising live sessions on `kind`.
const fn feature(kind: LiveEngineKind) -> &'static str {
    match kind {
        LiveEngineKind::NvidiaStreaming => "live.nvidia_streaming",
        LiveEngineKind::Parakeet => "live.parakeet",
        LiveEngineKind::Whisper => "live.whisper",
    }
}

/// Advertised beside `live.nvidia_streaming` while the streaming engine serves the multilingual
/// set: the API lists that engine's languages from it.
const MULTILINGUAL_STREAMING: &str = "live.nvidia_streaming.multilingual";
/// Advertised beside `live.nvidia_streaming` while the streaming engine serves the English set,
/// with or without the multilingual one: the model library says which models serve.
const ENGLISH_STREAMING: &str = "live.nvidia_streaming.english";

/// The features of the live engine `kinds` served, with the streaming one on `sets`.
fn advertised(
    kinds: impl IntoIterator<Item = LiveEngineKind>,
    sets: &[LiveStreamingSet],
) -> Vec<&'static str> {
    let mut features = Vec::new();
    for kind in kinds {
        features.push(feature(kind));
        if kind == LiveEngineKind::NvidiaStreaming {
            if sets.contains(&LiveStreamingSet::Nemotron35) {
                features.push(MULTILINGUAL_STREAMING);
            }
            if sets.contains(&LiveStreamingSet::NemotronEn) {
                features.push(ENGLISH_STREAMING);
            }
        }
    }
    features
}

impl LiveMount {
    /// The `live.<kind>` features to advertise: a kind with slots and a loaded ASR engine, and
    /// [`MULTILINGUAL_STREAMING`] with a streaming engine on the multilingual set. The API offers
    /// only these, so it never mints a token for a kind this engine cannot serve.
    pub(crate) fn features(&self) -> Vec<&'static str> {
        self.feature_source()()
    }

    /// [`Self::features`] as the engine asks it at every capacity read: a streaming set installed
    /// while the engine runs is advertised at once, and the streaming kind only while a set is
    /// served.
    pub(crate) fn feature_source(&self) -> crate::state::LiveFeatures {
        let (svc, streaming) = (Arc::clone(&self.svc), self.streaming.clone());
        Arc::new(move || {
            let sets = streaming
                .as_ref()
                .map(crate::live_stream::StreamingSets::sets)
                .unwrap_or_default();
            let kinds = svc
                .parts
                .asr
                .iter()
                .map(|a| a.kind())
                .filter(|k| svc.slots.capacity(*k) > 0)
                .filter(|k| *k != LiveEngineKind::NvidiaStreaming || !sets.is_empty());
            advertised(kinds, &sets)
        })
    }

    /// The installer's hook that serves a streaming set installed while the engine runs.
    pub(crate) fn streaming_hook(&self) -> Option<Arc<dyn crate::models::install::Activate>> {
        self.streaming.clone().map(|s| {
            Arc::new(crate::live_stream::StreamingHook(s))
                as Arc<dyn crate::models::install::Activate>
        })
    }

    /// Runs the background work until `stop`: the revocation subscriber, key reloads every
    /// 60 s and on SIGHUP, and the idle-slot sweep.
    pub(crate) fn spawn_background(&self, tasks: &TaskTracker, stop: &CancellationToken) {
        tasks.spawn(revoke::listen(
            self.redis.clone(),
            self.svc.revocations.clone(),
            stop.clone(),
        ));
        if let Some(sync) = &self.voiceprints {
            tasks.spawn(Arc::clone(sync).run(self.redis.clone(), stop.clone()));
        }
        tasks.spawn(reload_keys(Arc::clone(&self.svc), stop.clone()));
        if let Some(cap) = &self.cap {
            cap.spawn_gate(tasks, stop);
        }
        tasks.spawn(sweep(Arc::clone(&self.svc), stop.clone()));
    }
}

async fn reload_keys(svc: Arc<LiveService>, stop: CancellationToken) {
    let mut hup = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::hangup()).ok();
    let mut tick = tokio::time::interval(KEY_RELOAD);
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    loop {
        let hangup = async {
            match hup.as_mut() {
                Some(s) => drop(s.recv().await),
                None => std::future::pending().await,
            }
        };
        tokio::select! {
            () = stop.cancelled() => return,
            _ = tick.tick() => {}
            () = hangup => {}
        }
        match svc.keys.reload() {
            Ok(n) => tracing::debug!(keys = n, "live keys reloaded"),
            Err(e) => tracing::warn!(error = %e, "live keys not reloaded; the previous set stays"),
        }
    }
}

async fn sweep(svc: Arc<LiveService>, stop: CancellationToken) {
    let mut tick = tokio::time::interval(SWEEP);
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    loop {
        tokio::select! {
            () = stop.cancelled() => return,
            _ = tick.tick() => {}
        }
        for sid in svc.slots.sweep_idle(Instant::now()) {
            tracing::info!(%sid, "idle live slot swept");
        }
        svc.publish_slots();
    }
}

/// The call metadata naming the engine that makes a `LiveControl` call (`live.engine_name`).
/// With several engines in one deployment the API checks a session token's `eng` against it, so
/// a token minted for one engine is refused when another engine presents it.
pub(crate) const ENGINE_NAME_HEADER: &str = "ot-engine-name";

/// `LiveControl` over gRPC to the API, with the internal secret and this engine's name on every
/// call.
pub(crate) struct TonicLiveControl {
    client: pb::live_control_service_client::LiveControlServiceClient<Channel>,
    authorization: tonic::metadata::MetadataValue<tonic::metadata::Ascii>,
    engine_name: tonic::metadata::MetadataValue<tonic::metadata::Ascii>,
}

impl TonicLiveControl {
    pub(crate) fn new(url: &str, secret: &Secret, engine_name: &str) -> Result<Self, String> {
        let channel = Endpoint::from_shared(url.to_owned())
            .map_err(|e| format!("live.control_url: {e}"))?
            .connect_timeout(CONTROL_CONNECT)
            .connect_lazy();
        let authorization = tonic::metadata::MetadataValue::try_from(secret.header_value())
            .map_err(|_| "the internal secret is not a valid header value".to_owned())?;
        let engine_name = tonic::metadata::MetadataValue::try_from(engine_name)
            .map_err(|_| "live.engine_name is not a valid header value".to_owned())?;
        Ok(Self {
            client: pb::live_control_service_client::LiveControlServiceClient::new(channel),
            authorization,
            engine_name,
        })
    }

    /// A handle to the shared channel.
    pub(crate) fn client(
        &self,
    ) -> pb::live_control_service_client::LiveControlServiceClient<Channel> {
        self.client.clone()
    }

    pub(crate) fn request<T>(&self, body: T) -> tonic::Request<T> {
        let mut req = tonic::Request::new(body);
        let metadata = req.metadata_mut();
        metadata.insert("authorization", self.authorization.clone());
        metadata.insert(ENGINE_NAME_HEADER, self.engine_name.clone());
        req
    }
}

/// A refusal ends the session; anything else may be retried.
fn control_error(status: &tonic::Status) -> ControlError {
    match status.code() {
        tonic::Code::PermissionDenied | tonic::Code::NotFound | tonic::Code::Unauthenticated => {
            ControlError::Refused(status.message().to_owned())
        }
        _ => ControlError::Unavailable(status.to_string()),
    }
}

#[async_trait]
impl LiveControl for TonicLiveControl {
    async fn heartbeat(&self, session_token: &str, duration_s: f64) -> Result<(), ControlError> {
        let req = self.request(pb::HeartbeatRequest {
            session_token: session_token.to_owned(),
            duration_s,
        });
        self.client
            .clone()
            .heartbeat(req)
            .await
            .map(|_| ())
            .map_err(|s| control_error(&s))
    }

    async fn checkpoint(
        &self,
        session_token: &str,
        checkpoint: &Checkpoint,
    ) -> Result<(), ControlError> {
        let mut req = self.request(checkpoint_to_pb(session_token, checkpoint));
        // The API stops working on an attempt the engine has given up on (the `grpc-timeout`
        // header): https://docs.rs/tonic/0.14.9/tonic/struct.Request.html#method.set_timeout
        req.set_timeout(CHECKPOINT_RETRY.timeout);
        self.client
            .clone()
            .checkpoint(req)
            .await
            .map(|_| ())
            .map_err(|s| control_error(&s))
    }

    async fn session_ended(
        &self,
        session_token: &str,
        ended: &SessionEnd,
    ) -> Result<(), ControlError> {
        let req = self.request(ended_to_pb(session_token, ended));
        self.client
            .clone()
            .session_ended(req)
            .await
            .map(|_| ())
            .map_err(|s| control_error(&s))
    }
}

fn segment_to_pb(s: &FinalSegment) -> pb::LiveSegment {
    pb::LiveSegment {
        segment: Some(pb::Segment {
            text: s.text.clone(),
            start_s: s.start,
            end_s: s.end,
            words: s
                .words
                .iter()
                .map(|w| pb::Word {
                    word: w.w.clone(),
                    start_s: w.start,
                    end_s: w.end,
                    probability: f64::from(w.conf),
                })
                .collect(),
        }),
        speaker: s.speaker,
    }
}

fn checkpoint_to_pb(token: &str, c: &Checkpoint) -> pb::CheckpointRequest {
    pb::CheckpointRequest {
        session_token: token.to_owned(),
        seq: c.seq,
        duration_s: c.duration_s,
        live_segments: c.segments.iter().map(segment_to_pb).collect(),
        archive: None,
    }
}

/// The segments layout when there is an archive; with none, the prefix is empty and the layout
/// unset, which the API reads as "no archive" either way.
fn ended_to_pb(token: &str, e: &SessionEnd) -> pb::SessionEndedRequest {
    let a = &e.archive;
    let layout = if a.object_prefix.is_empty() {
        pb::ArchiveLayout::Unspecified
    } else {
        pb::ArchiveLayout::Segments
    };
    pb::SessionEndedRequest {
        session_token: token.to_owned(),
        reason: e.reason.as_str().to_owned(),
        duration_s: e.duration_s,
        // Segments layout: the prefix, no single object's size or hash (proto ArchiveLayout).
        object_key: a.object_prefix.clone(),
        bytes: 0,
        sha256: String::new(),
        archive_complete: a.complete,
        archive_layout: layout.into(),
        total_samples: a.total_samples,
        segments: a.segments,
        pcm_sha256: a.pcm_sha256.clone(),
        holes: a
            .holes
            .iter()
            .map(|h| pb::ArchiveHole {
                first_sample: h.first_sample,
                samples: h.samples,
            })
            .collect(),
        tail_live_segments: e.tail.iter().map(segment_to_pb).collect(),
        provenance: Some(pb::Provenance {
            asr_provider: e.asr_provider.clone(),
            asr_model: e.asr_model.clone(),
            engine_version: e.engine_version.clone(),
            ..pb::Provenance::default()
        }),
        pins: Vec::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_live_feature_is_in_the_contract() {
        for kind in LiveEngineKind::ALL {
            assert!(
                ot_engine_proto::FEATURES.contains(&feature(kind)),
                "{kind:?}"
            );
        }
        assert!(ot_engine_proto::FEATURES.contains(&MULTILINGUAL_STREAMING));
        assert!(ot_engine_proto::FEATURES.contains(&ENGLISH_STREAMING));
    }

    /// The API lists the streaming engine's languages from what the engine advertises: the
    /// multilingual feature rides beside the streaming one, only while that serves the
    /// multilingual set.
    #[test]
    fn the_multilingual_streaming_feature_follows_the_served_set() {
        use LiveEngineKind::{NvidiaStreaming, Parakeet};
        use ot_engine_config::LiveStreamingSet::{Nemotron35, NemotronEn};

        assert_eq!(
            advertised([NvidiaStreaming, Parakeet], &[Nemotron35]),
            [
                "live.nvidia_streaming",
                MULTILINGUAL_STREAMING,
                "live.parakeet"
            ]
        );
        assert_eq!(
            advertised([NvidiaStreaming, Parakeet], &[NemotronEn]),
            ["live.nvidia_streaming", ENGLISH_STREAMING, "live.parakeet"]
        );
        // Both installed: English by default, the multilingual set for the other languages.
        assert_eq!(
            advertised([NvidiaStreaming], &[NemotronEn, Nemotron35]),
            [
                "live.nvidia_streaming",
                MULTILINGUAL_STREAMING,
                ENGLISH_STREAMING
            ]
        );
        assert_eq!(advertised([Parakeet], &[Nemotron35]), ["live.parakeet"]);
    }

    #[test]
    fn only_a_refusal_ends_the_session() {
        let refused = [
            tonic::Code::PermissionDenied,
            tonic::Code::NotFound,
            tonic::Code::Unauthenticated,
        ];
        for code in refused {
            assert!(matches!(
                control_error(&tonic::Status::new(code, "x")),
                ControlError::Refused(_)
            ));
        }
        for code in [
            tonic::Code::Unavailable,
            tonic::Code::DeadlineExceeded,
            tonic::Code::Internal,
        ] {
            assert!(matches!(
                control_error(&tonic::Status::new(code, "x")),
                ControlError::Unavailable(_)
            ));
        }
    }

    #[test]
    fn a_checkpoint_message_carries_its_seq_and_segments_and_no_archive_state() {
        let c = Checkpoint {
            seq: 4,
            duration_s: 90.0,
            segments: vec![FinalSegment {
                text: "hi".into(),
                start: 0.0,
                end: 0.5,
                speaker: Some(2),
                words: Vec::new(),
            }],
        };
        let req = checkpoint_to_pb("tok", &c);
        assert_eq!((req.session_token.as_str(), req.seq), ("tok", 4));
        assert!((req.duration_s - 90.0).abs() < f64::EPSILON);
        assert_eq!(req.live_segments.len(), 1);
        assert_eq!(req.live_segments[0].speaker, Some(2));
        assert!(
            req.archive.is_none(),
            "the bucket, not the checkpoint, holds the upload"
        );
    }

    fn end_with(archive: ot_engine_live::parts::ArchiveOutcome) -> SessionEnd {
        use ot_engine_live::protocol::{EndReason, Word};
        SessionEnd {
            reason: EndReason::ClientStop,
            duration_s: 2.5,
            archive,
            tail: vec![
                FinalSegment {
                    text: "hi".into(),
                    start: 0.0,
                    end: 0.5,
                    speaker: Some(2),
                    words: vec![Word {
                        w: "hi".into(),
                        start: 0.0,
                        end: 0.5,
                        conf: 0.5,
                        speaker: None,
                    }],
                },
                FinalSegment {
                    text: "yo".into(),
                    start: 1.0,
                    end: 1.5,
                    speaker: None,
                    words: Vec::new(),
                },
            ],
            asr_provider: "ot-engine/live".into(),
            asr_model: "m".into(),
            engine_version: "0.8.0".into(),
        }
    }

    #[test]
    fn the_end_message_carries_the_tail_speaker_and_the_segments_archive() {
        use ot_engine_live::parts::{ArchiveHole, ArchiveOutcome};
        let req = ended_to_pb(
            "tok",
            &end_with(ArchiveOutcome {
                object_prefix: "live-parts/f/".into(),
                total_samples: 480_000,
                segments: 2,
                pcm_sha256: "ab".repeat(32),
                holes: vec![ArchiveHole {
                    first_sample: 160_000,
                    samples: 160_000,
                }],
                complete: false,
            }),
        );
        assert_eq!(
            (req.reason.as_str(), req.object_key.as_str(), req.bytes),
            ("client_stop", "live-parts/f/", 0)
        );
        assert!(req.sha256.is_empty());
        assert_eq!(req.archive_layout(), pb::ArchiveLayout::Segments);
        assert_eq!((req.total_samples, req.segments), (480_000, 2));
        assert_eq!(req.pcm_sha256, "ab".repeat(32));
        assert_eq!(
            req.holes,
            [pb::ArchiveHole {
                first_sample: 160_000,
                samples: 160_000
            }]
        );
        assert!(!req.archive_complete);
        assert_eq!(req.tail_live_segments[0].speaker, Some(2));
        assert_eq!(req.tail_live_segments[1].speaker, None);
        assert_eq!(req.provenance.unwrap().asr_model, "m");
    }

    #[test]
    fn with_no_archive_the_end_message_names_no_object_and_no_layout() {
        let req = ended_to_pb(
            "tok",
            &end_with(ot_engine_live::parts::ArchiveOutcome::none()),
        );
        assert!(req.object_key.is_empty());
        assert_eq!(req.archive_layout(), pb::ArchiveLayout::Unspecified);
        assert!(!req.archive_complete);
        assert!(req.holes.is_empty());
    }
}
