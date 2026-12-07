//! Test support (feature `test-support`): Ed25519 live-token keys derived from fixed seeds, and
//! an in-memory `jti` store. For the tests of this crate and of the server that mounts the
//! route; nothing in a build without the feature can reach them.
//!
//! Docs: <https://docs.rs/ed25519-dalek/3.0.0/ed25519_dalek/struct.SigningKey.html#method.from_bytes>
//! (a key pair from a seed, so no key file is committed), RFC 8410 sections 4 and 7 (the
//! SubjectPublicKeyInfo and PKCS#8 encodings of an Ed25519 key),
//! <https://docs.rs/jsonwebtoken/12.0.0/jsonwebtoken/struct.EncodingKey.html#method.from_ed_der>.

use std::collections::HashSet;
use std::path::Path;
use std::sync::Mutex;

use async_trait::async_trait;
use base64::Engine as _;
use jsonwebtoken::{Algorithm, EncodingKey, Header};

use crate::auth::{JtiStore, LiveClaims, TOKEN_TYPE};

/// An Ed25519 key pair derived from a seed, signing live tokens as the API does.
pub struct TestKey {
    /// The key id: the token header's `kid` and the `<kid>.pub.pem` file name.
    pub kid: String,
    seed: [u8; 32],
    public: [u8; 32],
}

/// Never prints the seed: it is the private key.
impl std::fmt::Debug for TestKey {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("TestKey")
            .field("kid", &self.kid)
            .finish_non_exhaustive()
    }
}

impl TestKey {
    /// The key pair whose seed is 32 bytes of `seed`.
    #[must_use]
    pub fn new(kid: &str, seed: u8) -> Self {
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

    /// The PKCS#8 v1 DER of the private key (RFC 8410 section 7).
    fn pkcs8(&self) -> Vec<u8> {
        let mut der = vec![
            0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22,
            0x04, 0x20,
        ];
        der.extend_from_slice(&self.seed);
        der
    }

    /// The SubjectPublicKeyInfo PEM (RFC 8410 section 4), what the key directory holds.
    #[must_use]
    pub fn public_pem(&self) -> String {
        let mut der = vec![
            0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00,
        ];
        der.extend_from_slice(&self.public);
        let b64 = base64::engine::general_purpose::STANDARD.encode(der);
        format!("-----BEGIN PUBLIC KEY-----\n{b64}\n-----END PUBLIC KEY-----\n")
    }

    /// Writes `<kid>.pub.pem` into the key directory `dir`.
    ///
    /// # Errors
    ///
    /// When the file cannot be written.
    pub fn write_public(&self, dir: &Path) -> std::io::Result<()> {
        std::fs::write(dir.join(format!("{}.pub.pem", self.kid)), self.public_pem())
    }

    /// A live token over `claims`.
    ///
    /// # Errors
    ///
    /// As [`TestKey::sign_typ`].
    pub fn sign(&self, claims: &LiveClaims) -> jsonwebtoken::errors::Result<String> {
        self.sign_typ(TOKEN_TYPE, claims)
    }

    /// A token over `claims` with the header type `typ`.
    ///
    /// # Errors
    ///
    /// `jsonwebtoken`'s, which refuses only a malformed key (never one of these).
    pub fn sign_typ(&self, typ: &str, claims: &LiveClaims) -> jsonwebtoken::errors::Result<String> {
        let mut h = Header::new(Algorithm::EdDSA);
        h.typ = Some(typ.to_owned());
        h.kid = Some(self.kid.clone());
        jsonwebtoken::encode(&h, claims, &EncodingKey::from_ed_der(&self.pkcs8()))
    }
}

/// An in-memory `jti` store; [`MemJti::down`] is one that cannot be reached.
#[derive(Debug, Default)]
pub struct MemJti {
    seen: Mutex<HashSet<String>>,
    fail: bool,
}

impl MemJti {
    /// A store that answers every call with an error, as an unreachable Redis does.
    #[must_use]
    pub fn down() -> Self {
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
        Ok(self
            .seen
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .insert(jti.to_owned()))
    }
}
