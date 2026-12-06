//! Shared helpers of the live tests: key pairs from fixed seeds, token minting, a fake `jti`
//! store.

use std::collections::HashSet;
use std::path::Path;
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use base64::Engine as _;
use jsonwebtoken::{Algorithm, EncodingKey, Header};
use ot_engine_live::auth::{JtiStore, LiveClaims, TOKEN_TYPE};
use ot_engine_live::protocol::{Captions, IdentityDisplay, LiveEngineKind};

pub(crate) const ENGINE: &str = "engine-1";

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
