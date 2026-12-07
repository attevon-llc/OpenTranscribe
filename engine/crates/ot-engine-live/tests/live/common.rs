//! Shared helpers of the live tests: key pairs from fixed seeds, token minting, fakes of the
//! `jti` store and `LiveControl`, and a served `/v1/live` route.

use std::collections::HashSet;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use base64::Engine as _;
use jsonwebtoken::{Algorithm, EncodingKey, Header};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_live::auth::{JtiStore, KeySet, LiveClaims, TOKEN_TYPE};
use ot_engine_live::control::{ControlError, LiveControl, SessionEnd};
use ot_engine_live::parts::LiveParts;
use ot_engine_live::protocol::{Captions, IdentityDisplay, LiveEngineKind};
use ot_engine_live::revoke::Revocations;
use ot_engine_live::service::{LiveService, LiveSettings, SessionAdmission};
use ot_engine_live::slots::SlotTable;
use tokio_util::sync::CancellationToken;

pub(crate) const ENGINE: &str = "engine-1";
pub(crate) const ORIGIN: &str = "https://ot.example";

/// An Ed25519 key pair derived from `seed`.
pub(crate) struct TestKey {
    pub(crate) kid: String,
    seed: [u8; 32],
    public: [u8; 32],
}

impl TestKey {
    pub(crate) fn new(kid: &str, seed: u8) -> Self {
        let seed = [seed; 32];
        let public = ed25519_dalek::SigningKey::from_bytes(&seed)
            .verifying_key()
            .to_bytes();
        Self {
            kid: kid.to_owned(),
            seed,
            public,
        }
    }

    /// The PKCS#8 v1 DER of the private key (RFC 8410 §7).
    fn pkcs8(&self) -> Vec<u8> {
        let mut der = vec![
            0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22,
            0x04, 0x20,
        ];
        der.extend_from_slice(&self.seed);
        der
    }

    /// The SubjectPublicKeyInfo PEM (RFC 8410 §4), what the key directory holds.
    pub(crate) fn public_pem(&self) -> String {
        let mut der = vec![
            0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00,
        ];
        der.extend_from_slice(&self.public);
        let b64 = base64::engine::general_purpose::STANDARD.encode(der);
        format!("-----BEGIN PUBLIC KEY-----\n{b64}\n-----END PUBLIC KEY-----\n")
    }

    pub(crate) fn write_public(&self, dir: &Path) {
        std::fs::write(dir.join(format!("{}.pub.pem", self.kid)), self.public_pem()).unwrap();
    }

    pub(crate) fn sign(&self, claims: &LiveClaims) -> String {
        self.sign_typ(TOKEN_TYPE, claims)
    }

    pub(crate) fn sign_typ(&self, typ: &str, claims: &LiveClaims) -> String {
        let mut h = Header::new(Algorithm::EdDSA);
        h.typ = Some(typ.to_owned());
        h.kid = Some(self.kid.clone());
        jsonwebtoken::encode(&h, claims, &EncodingKey::from_ed_der(&self.pkcs8())).unwrap()
    }
}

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
    }
}

/// An in-memory `jti` store; `fail` makes it unreachable.
#[derive(Default)]
pub(crate) struct MemJti {
    seen: Mutex<HashSet<String>>,
    pub(crate) fail: bool,
}

impl MemJti {
    pub(crate) fn down() -> Self {
        Self {
            fail: true,
            ..Self::default()
        }
    }
}

#[async_trait]
impl JtiStore for MemJti {
    async fn burn(&self, jti: &str) -> Result<bool, String> {
        if self.fail {
            return Err("connection refused".to_owned());
        }
        Ok(self.seen.lock().unwrap().insert(jti.to_owned()))
    }
}

/// A `LiveControl` that answers every heartbeat with `reply`.
pub(crate) struct FakeControl {
    pub(crate) refuse: bool,
    pub(crate) beats: Mutex<u32>,
    pub(crate) ended: Mutex<Vec<(String, SessionEnd)>>,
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

    async fn session_ended(&self, token: &str, ended: &SessionEnd) -> Result<(), ControlError> {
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
    let key = TestKey::new("k1", 7);
    let dir = tempfile::tempdir().unwrap();
    key.write_public(dir.path());
    let control = Arc::new(FakeControl {
        refuse,
        beats: Mutex::new(0),
        ended: Mutex::new(Vec::new()),
    });
    let svc = Arc::new(LiveService {
        settings: settings.clone(),
        keys: Arc::new(KeySet::load(dir.path()).unwrap()),
        jti: Arc::new(MemJti::default()),
        slots: SlotTable::new([(LiveEngineKind::Parakeet, slots)], settings.idle),
        admission,
        parts,
        control: Arc::clone(&control) as Arc<dyn LiveControl>,
        revocations: Revocations::default(),
        metrics: Arc::new(EngineMetrics::default()),
        shutdown: CancellationToken::new(),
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
