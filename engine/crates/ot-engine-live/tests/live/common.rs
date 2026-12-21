//! Shared helpers of the live tests: claims, a fake `LiveControl`, and a served `/v1/live`
//! route. The key pairs and the in-memory `jti` store are the crate's `testing` module.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::auth::{KeySet, LiveClaims};
use ot_engine_live::control::{Checkpoint, ControlError, LiveControl, SessionEnd};
use ot_engine_live::parts::LiveParts;
use ot_engine_live::protocol::{Captions, IdentityDisplay, LiveEngineKind, ServerEvent};
use ot_engine_live::revoke::Revocations;
use ot_engine_live::service::{LiveService, LiveSettings, SessionAdmission};
use ot_engine_live::sink::EventSink;
use ot_engine_live::slots::SlotTable;
pub(crate) use ot_engine_live::testing::{MemJti, TestKey};
use tokio_util::sync::CancellationToken;
use tokio_util::task::TaskTracker;

pub(crate) const ENGINE: &str = "engine-1";
pub(crate) const ORIGIN: &str = "https://ot.example";

pub(crate) fn now_s() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
}

/// Valid claims for [`ENGINE`], issued now.
pub(crate) fn claims() -> LiveClaims {
    let now = now_s();
    LiveClaims {
        iss: "opentranscribe-api".to_owned(),
        aud: "ot-engine-live".to_owned(),
        sub: "user-1".to_owned(),
        sid: uuid::Uuid::new_v4().to_string(),
        fid: "file-1".to_owned(),
        eng: ENGINE.to_owned(),
        org: None,
        jti: uuid::Uuid::new_v4().to_string(),
        iat: now,
        nbf: now,
        exp: now + 60,
        lang: "en".to_owned(),
        engs: vec![LiveEngineKind::Parakeet],
        max_s: 60,
        vp: false,
        idp: IdentityDisplay::SuggestionOnly,
        txt: Captions::Live,
        fk: "fk".to_owned(),
        wm: None,
        pm: None,
    }
}

/// A `LiveControl` that answers every heartbeat with `reply`.
pub(crate) struct FakeControl {
    pub(crate) refuse: bool,
    pub(crate) beats: Mutex<u32>,
    pub(crate) ended: Mutex<Vec<(String, SessionEnd)>>,
    /// Every checkpoint call, stored or not.
    pub(crate) checkpoints: Mutex<Vec<Checkpoint>>,
    /// Checkpoint calls answered `Unavailable` before the first is stored.
    pub(crate) fail_checkpoints: Mutex<u32>,
    /// How long `SessionEnded` takes before it is recorded (a slow API).
    pub(crate) end_delay: Mutex<Duration>,
}

#[async_trait]
impl LiveControl for FakeControl {
    async fn heartbeat(&self, _token: &str, _duration_s: f64) -> Result<(), ControlError> {
        *self.beats.lock().unwrap() += 1;
        if self.refuse {
            return Err(ControlError::Refused("session ended".to_owned()));
        }
        Ok(())
    }

    async fn checkpoint(&self, _token: &str, checkpoint: &Checkpoint) -> Result<(), ControlError> {
        self.checkpoints.lock().unwrap().push(checkpoint.clone());
        let mut failing = self.fail_checkpoints.lock().unwrap();
        if *failing > 0 {
            *failing -= 1;
            return Err(ControlError::Unavailable("down".to_owned()));
        }
        Ok(())
    }

    async fn session_ended(&self, token: &str, ended: &SessionEnd) -> Result<(), ControlError> {
        let delay = *self.end_delay.lock().unwrap();
        tokio::time::sleep(delay).await;
        self.ended
            .lock()
            .unwrap()
            .push((token.to_owned(), ended.clone()));
        Ok(())
    }
}

/// Short timers so the socket tests run in real time.
pub(crate) fn settings() -> LiveSettings {
    let mut s = LiveSettings::new(ENGINE, vec![ORIGIN.to_owned()], 2, Duration::from_secs(30));
    s.start_timeout = Duration::from_millis(300);
    s.stall_limit = Duration::from_millis(500);
    s.close_grace = Duration::from_millis(500);
    s.check_every = Duration::from_millis(50);
    s
}

pub(crate) struct Harness {
    pub(crate) key: TestKey,
    pub(crate) svc: Arc<LiveService>,
    pub(crate) addr: std::net::SocketAddr,
    pub(crate) control: Arc<FakeControl>,
    _dir: tempfile::TempDir,
}

/// Serves `/v1/live` on a loopback port with `slots` Parakeet slots.
pub(crate) async fn serve(
    slots: u32,
    parts: LiveParts,
    settings: LiveSettings,
    refuse: bool,
) -> Harness {
    serve_with(slots, parts, settings, refuse, None).await
}

/// [`serve`] with a VRAM admission in front of the slots.
pub(crate) async fn serve_with(
    slots: u32,
    parts: LiveParts,
    settings: LiveSettings,
    refuse: bool,
    admission: Option<Arc<dyn SessionAdmission>>,
) -> Harness {
    serve_kinds(
        &[(LiveEngineKind::Parakeet, slots)],
        parts,
        settings,
        (refuse, admission),
    )
    .await
}

/// [`serve_with`] with `slots` of each kind listed.
pub(crate) async fn serve_kinds(
    slots: &[(LiveEngineKind, u32)],
    parts: LiveParts,
    settings: LiveSettings,
    (refuse, admission): (bool, Option<Arc<dyn SessionAdmission>>),
) -> Harness {
    let key = TestKey::new("k1", 7);
    let dir = tempfile::tempdir().unwrap();
    key.write_public(dir.path()).unwrap();
    let control = Arc::new(FakeControl {
        refuse,
        beats: Mutex::new(0),
        ended: Mutex::new(Vec::new()),
        checkpoints: Mutex::new(Vec::new()),
        fail_checkpoints: Mutex::new(0),
        end_delay: Mutex::new(Duration::ZERO),
    });
    let svc = Arc::new(LiveService {
        settings: settings.clone(),
        keys: Arc::new(KeySet::load(dir.path()).unwrap()),
        jti: Arc::new(MemJti::default()),
        slots: SlotTable::new(slots.iter().copied(), settings.idle),
        admission,
        parts,
        control: Arc::clone(&control) as Arc<dyn LiveControl>,
        revocations: Revocations::default(),
        metrics: Arc::new(EngineMetrics::default()),
        shutdown: CancellationToken::new(),
        tasks: TaskTracker::new(),
    });
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let app = ot_engine_live::ws::router(Arc::clone(&svc));
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    Harness {
        key,
        svc,
        addr,
        control,
        _dir: dir,
    }
}

/// Drains `sink` until `done` accepts what has arrived; fails after five seconds.
pub(crate) fn collect_until(
    sink: &EventSink,
    done: impl Fn(&[ServerEvent]) -> bool,
) -> Vec<ServerEvent> {
    let mut got = Vec::new();
    let give_up = Instant::now() + Duration::from_secs(5);
    while !done(&got) {
        assert!(Instant::now() < give_up, "timed out; got {got:?}");
        got.extend(sink.drain().into_iter().map(|f| f.event));
        std::thread::sleep(Duration::from_millis(5));
    }
    got
}

/// Each live window's job, of class `Live`, numbered from 1.
pub(crate) fn live_jobs() -> ot_engine_live::asr::backend_windows::JobSource {
    let next = std::sync::atomic::AtomicU64::new(1);
    Arc::new(move |_seconds| {
        let id = u128::from(next.fetch_add(1, std::sync::atomic::Ordering::Relaxed));
        ot_engine_asr::testing::job_ctx_for(
            id,
            ot_engine_core::Class::Live,
            ot_engine_core::FairnessKey::default(),
            CancellationToken::new(),
        )
        .map(|(ctx, _permit)| ctx)
        .map_err(|e| ot_engine_live::error::LiveError::Failed(format!("{e:?}")))
    })
}
