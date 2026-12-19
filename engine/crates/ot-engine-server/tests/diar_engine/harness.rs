//! An in-process engine whose models are the scripted backend and whose ingest is a fake that
//! reads the duration out of the path (`/audio/12s.wav` is twelve seconds of silence).

#![expect(
    clippy::expect_used,
    reason = "test helpers outside #[test] functions; a failed expect is a failed test"
)]

use std::net::SocketAddr;
use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, SystemTime};

use ot_engine_align::{AlignDevice, AlignProvenance, load_aligner};
use ot_engine_asr::testing::FakePcm;
use ot_engine_core::{AudioSeconds, EngineError, JobCtx, UserMessage};
use ot_engine_diar::embed::WindowRule;
use ot_engine_diar::fake::{FakeBackend, FakeLog, FakeScript};
use ot_engine_diar::gender::Probabilities;
use ot_engine_diar::{
    DiarBackend, GenderClassifier, GenderError, GenderPolicy, Runner, RunnerConfig, SpeakerGender,
};
use ot_engine_proto::v1 as pb;
use ot_engine_server::align::Alignment;
use ot_engine_server::asr::{self, AsrWiring, Recogniser};
use ot_engine_server::diar::{EmbedLimits, ModelInfo, PipelineSizes, Wiring, install};
use ot_engine_server::ingest::audio::AudioIngest;
use ot_engine_server::ingest::{BoxFuture, Ingest, IngestAsk, Ingested};
use ot_engine_server::routes::{Components, RouteCtx, RouteError};
use ot_engine_server::secret::Secret;
use ot_engine_server::serve;
use ot_engine_server::settings::Settings;
use tokio::sync::oneshot;

use crate::common::{self, SECRET};

/// Reads `/audio/<seconds>s.wav` as that many seconds of silence; `/audio/bad` is undecodable.
pub(crate) struct FakeIngest;

impl Ingest for FakeIngest {
    fn ingest<'a>(
        &'a self,
        ctx: &'a JobCtx,
        source: &'a pb::Source,
        _ask: IngestAsk,
    ) -> BoxFuture<'a, Result<Ingested, EngineError>> {
        Box::pin(async move {
            let Some(pb::source::Location::ScratchPath(path)) = &source.location else {
                return Err(EngineError::InvalidArgument(UserMessage("no path".into())));
            };
            let seconds: f64 = path
                .strip_prefix("/audio/")
                .and_then(|p| p.strip_suffix("s.wav"))
                .and_then(|p| p.parse().ok())
                .ok_or_else(|| {
                    EngineError::InvalidArgument(UserMessage("the media cannot be decoded".into()))
                })?;
            ctx.correct_duration(AudioSeconds(seconds));
            let pcm = Arc::new(FakePcm::complete(vec![
                0.0_f32;
                (seconds * 16_000.0) as usize
            ]));
            Ok(Ingested {
                pcm,
                waveform: Default::default(),
            })
        })
    }
}

/// A gender model that always answers male at 0.7 and counts the clips it was shown.
#[derive(Default)]
pub(crate) struct CountingGender {
    calls: std::sync::atomic::AtomicUsize,
}

impl CountingGender {
    pub(crate) fn calls(&self) -> usize {
        self.calls.load(std::sync::atomic::Ordering::SeqCst)
    }
}

impl GenderClassifier for CountingGender {
    fn classify(&self, _clip: &[f32]) -> Result<Probabilities, GenderError> {
        self.calls.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        Ok([0.3, 0.7])
    }
}

/// What a test chooses about its engine.
pub(crate) struct Options {
    pub script: FakeScript,
    pub ingest: bool,
    pub settings: fn(&mut Settings),
    /// Use the real ingest over this scratch directory instead of the fake.
    pub scratch: Option<std::path::PathBuf>,
    /// A recogniser to serve speech recognition with (`asr::install`).
    pub asr: Option<Arc<Recogniser>>,
    /// Load this gender model; `None` is an engine without one.
    pub gender: Option<Arc<dyn GenderClassifier>>,
    /// Serve English word alignment with the CTC snapshot in this directory on the host
    /// reference, stamped `ctc-align:fixture`; `None` is an engine without an aligner.
    pub align_en: Option<std::path::PathBuf>,
    /// Serve the `MediaService` over the shared media child (`media::register`), which needs
    /// the real ingest's scratch directory and ffmpeg.
    pub media: bool,
    /// Configure this path as `decode.ffmpeg_path` instead of the pinned test ffmpeg, to make a
    /// decoder child that cannot run (needs `scratch`).
    pub ffmpeg: Option<std::path::PathBuf>,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            script: FakeScript::default(),
            ingest: true,
            settings: |_| {},
            scratch: None,
            asr: None,
            gender: None,
            align_en: None,
            media: false,
            ffmpeg: None,
        }
    }
}

pub(crate) struct DiarEngine {
    pub http: SocketAddr,
    pub grpc: SocketAddr,
    pub log: Arc<FakeLog>,
    stop: Option<oneshot::Sender<()>>,
    done: tokio::task::JoinHandle<serve::Exit>,
}

const SIZES: PipelineSizes = PipelineSizes {
    head: 4,
    decode_diar: 2,
    diar_post: 4,
    diar_workers: 8,
    embed_workers: 8,
    ingest_workers: 4,
};

/// The decoder slots the defaults leave pending (measurement row S8; the real ingest and the
/// media runner refuse to build without them), and the pinned ffmpeg a host without
/// `/opt/ffmpeg` names in `OT_ENGINE_TEST_FFMPEG`.
pub(crate) fn decode_settings(settings: &mut Settings) {
    settings.config.decode.concurrency = ot_engine_config::Resolvable::Value(2);
    if let Ok(path) = std::env::var("OT_ENGINE_TEST_FFMPEG") {
        settings.config.decode.ffmpeg_path = path;
    }
}

/// A real-ingest test needs the pinned test ffmpeg; without it the engine answers every decode
/// with "media decoding is unavailable", which reads as a product bug. Fail with the cause.
fn require_ffmpeg(settings: &Settings) {
    let path = &settings.config.decode.ffmpeg_path;
    assert!(
        Path::new(path).is_file(),
        "the pinned test ffmpeg is required at {path}: set OT_ENGINE_TEST_FFMPEG to `scripts/engine/engine-test-ffmpeg.sh`'s output (`scripts/engine/engine-cargo-hook.sh test` does)"
    );
}

/// Points every directory the engine writes under `dir`, so a test needs no system path, and
/// gives the real ingest its decoder settings.
fn use_scratch(settings: &mut Settings, dir: &Path) {
    decode_settings(settings);
    settings.config.scratch.root = dir.display().to_string();
    settings.config.scratch.spool_dir = dir.join("spool").display().to_string();
    settings.config.openai.upload_dir = Some(dir.join("uploads").display().to_string());
}

fn runner_config() -> RunnerConfig {
    RunnerConfig {
        diar_queue_size: 16,
        embed_queue_size: 64,
        max_files_per_unit: 1,
        max_windows_per_unit: 32,
        diar_queue_delay: Duration::ZERO,
        embed_queue_delay: Duration::ZERO,
        finish_workers: 2,
        finish_capacity: 4,
        backfill_min_share: 0.0,
        live_reserve: Duration::ZERO,
        live_follow_up: ot_engine_diar::DEFAULT_LIVE_FOLLOW_UP,
    }
}

/// The real ingest over the scratch directory, else the fake one, else none.
fn ingest_of(
    ctx: &RouteCtx<'_>,
    scratch: bool,
    fake: bool,
) -> Result<Option<Arc<dyn Ingest>>, RouteError> {
    if scratch {
        return Ok(Some(Arc::new(AudioIngest::from_config(
            &ctx.settings.config,
            Arc::clone(ctx.metrics),
        )?)));
    }
    Ok(fake.then(|| Arc::new(FakeIngest) as _))
}

pub(crate) async fn start(opts: Options) -> DiarEngine {
    let log = FakeLog::new();
    let mut settings = common::settings();
    (opts.settings)(&mut settings);
    if let Some(dir) = &opts.scratch {
        use_scratch(&mut settings, dir);
    }
    if let Some(path) = &opts.ffmpeg {
        settings.config.decode.ffmpeg_path = path.display().to_string();
    } else if opts.scratch.is_some() {
        require_ffmpeg(&settings);
    }
    let scratch = opts.scratch.is_some();
    let recogniser = opts.asr.clone();
    let gender = opts.gender.clone();
    let align_en = opts.align_en.clone();
    let media = opts.media;
    let register_log = Arc::clone(&log);
    let register = move |ctx: &RouteCtx<'_>, c: &mut Components| -> Result<(), RouteError> {
        if media {
            ot_engine_server::media::register(ctx, c)?;
        }
        let backend = FakeBackend::new(opts.script, register_log);
        let caps = backend.capabilities().clone();
        let runner = Runner::spawn(
            backend,
            runner_config(),
            Arc::clone(ctx.metrics),
            ctx.readiness.fault_latch(),
            tokio::runtime::Handle::current(),
        )?;
        let ingest = ingest_of(ctx, scratch, opts.ingest)?;
        let sizes = SIZES;
        if let Some(recogniser) = recogniser {
            asr::install(
                c,
                AsrWiring {
                    recogniser,
                    model: "whisper-large-v3-turbo@fixture".into(),
                    ingest: None,
                    sizes,
                    align: aligner(align_en.as_deref())?,
                },
            );
        }
        install(
            ctx,
            c,
            Wiring {
                runner: runner.handle(),
                owner: Some(runner),
                ingest,
                info: ModelInfo {
                    caps,
                    models_dir: "/models".into(),
                    verified_at: SystemTime::UNIX_EPOCH,
                    tune: ot_engine_diar::tune::TuneState::Absent,
                },
                window_rule: WindowRule::TileTo10s,
                embed: EmbedLimits {
                    max_windows_per_unit: 32,
                    max_windows_per_request: 16,
                },
                sizes,
                card: None,
                gender: gender.map(|model| SpeakerGender::new(model, GenderPolicy::default())),
            },
        )?;
        if media {
            ot_engine_server::media::register_service(ctx, c)?;
        }
        Ok(())
    };
    let secret = Secret::from_bytes(SECRET.as_bytes()).expect("secret");
    let bound = serve::bind(settings, secret, register).await.expect("bind");
    let http = bound.http_addr().expect("http addr");
    let grpc = bound.grpc_addr().expect("grpc addr");
    let readiness = bound.readiness();
    let (stop, stopped) = oneshot::channel::<()>();
    let done = tokio::spawn(bound.run(async move {
        let _ = stopped.await;
    }));
    for _ in 0..200 {
        if readiness.is_ready() && tokio::net::TcpStream::connect(grpc).await.is_ok() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    DiarEngine {
        http,
        grpc,
        log,
        stop: Some(stop),
        done,
    }
}

impl DiarEngine {
    pub(crate) async fn stop(mut self) {
        if let Some(s) = self.stop.take() {
            let _ = s.send(());
        }
        let _ = self.done.await;
    }

    pub(crate) async fn channel(&self) -> tonic::transport::Channel {
        tonic::transport::Endpoint::from_shared(format!("http://{}", self.grpc))
            .expect("endpoint")
            .connect_timeout(Duration::from_secs(5))
            .timeout(Duration::from_secs(30))
            .connect()
            .await
            .expect("connect")
    }
}

/// The reply of an HTTP call.
pub(crate) struct Reply {
    pub status: u16,
    pub body: String,
}

/// POSTs `body` to `path`, with the secret unless `auth` is false.
pub(crate) async fn post(
    addr: SocketAddr,
    path: &str,
    body: &str,
    auth: bool,
    extra: &[(&str, &str)],
) -> Reply {
    use http_body_util::{BodyExt, Full};
    use hyper::body::Bytes;
    let stream = tokio::net::TcpStream::connect(addr).await.expect("connect");
    let (mut sender, conn) =
        hyper::client::conn::http1::handshake(hyper_util::rt::TokioIo::new(stream))
            .await
            .expect("handshake");
    tokio::spawn(conn);
    let mut req = hyper::Request::post(path)
        .header("host", addr.to_string())
        .header("content-type", "application/json");
    if auth {
        req = req.header("authorization", format!("Bearer {SECRET}"));
    }
    for (k, v) in extra {
        req = req.header(*k, *v);
    }
    let resp = sender
        .send_request(
            req.body(Full::new(Bytes::from(body.to_owned())))
                .expect("request"),
        )
        .await
        .expect("send");
    let status = resp.status().as_u16();
    let bytes = resp.into_body().collect().await.expect("body").to_bytes();
    Reply {
        status,
        body: String::from_utf8_lossy(&bytes).into_owned(),
    }
}

/// The English aligner of `Options::align_en`, or none.
fn aligner(dir: Option<&Path>) -> Result<Alignment, RouteError> {
    let Some(dir) = dir else {
        return Ok(Alignment::default());
    };
    let provenance = AlignProvenance {
        repository: "ot-encoder-fixtures/w2v-ctc".into(),
        revision: "fixture".into(),
        license: "Apache-2.0".into(),
    };
    let aligner = load_aligner(dir, &provenance, AlignDevice::Host, 10.0)
        .map_err(|e| RouteError::from(e.to_string()))?;
    Ok(Alignment::default().with("en", aligner, "ctc-align:fixture".into()))
}
