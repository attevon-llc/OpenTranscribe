//! The live token check.
//!
//! A compact JWS signed by the API with Ed25519 (`alg: EdDSA`, RFC 8037), header
//! `typ: ot-live+jwt`. The verifier accepts exactly that algorithm and type (RFC 8725 §3.1,
//! §3.11): `alg: none` does not parse, and an HMAC token "signed" with the public key bytes is
//! refused before any key is used because `EdDSA` is the only algorithm allowed.
//!
//! The public keys sit one per file in `live.keys_dir` as `<kid>.pub.pem`; [`KeySet::reload`]
//! re-reads the directory (every 60 s and on SIGHUP, wired by the server).
//!
//! Each token is single use: [`JtiStore::burn`] runs `SET live:jti:<jti> 1 NX EX 120` on
//! Redis at the handshake. A token seen before, or a store that cannot answer, refuses the
//! socket (fail closed).
//!
//! Docs: <https://docs.rs/jsonwebtoken/12.0.0/jsonwebtoken/struct.Validation.html>,
//! <https://www.rfc-editor.org/rfc/rfc8037>, <https://www.rfc-editor.org/rfc/rfc8725>,
//! <https://redis.io/docs/latest/commands/set/> (`NX`, `EX`).

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, PoisonError, RwLock};
use std::time::Duration;

use async_trait::async_trait;
use jsonwebtoken::{Algorithm, DecodingKey, Validation};
use serde::{Deserialize, Serialize};

use crate::protocol::{Captions, IdentityDisplay, LiveEngineKind};

/// `iss` of every live token.
pub(crate) const ISSUER: &str = "opentranscribe-api";
/// `aud` of every live token.
pub(crate) const AUDIENCE: &str = "ot-engine-live";
/// The JWS `typ`.
pub const TOKEN_TYPE: &str = "ot-live+jwt";
/// Clock leeway for `nbf` and `exp`, s.
pub(crate) const LEEWAY_S: u64 = 5;
/// Longest `exp − iat` the API mints, s.
pub(crate) const MAX_LIFETIME_S: u64 = 60;
/// How long a burnt `jti` is remembered, s (longer than any token lives).
pub(crate) const JTI_TTL_S: u64 = 120;

/// The claims of a live token.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveClaims {
    /// Always `ISSUER`.
    pub iss: String,
    /// Always `AUDIENCE`.
    pub aud: String,
    /// User uuid.
    pub sub: String,
    /// Live session uuid (the sequence's correlation id).
    pub sid: String,
    /// Media file uuid (logs only).
    pub fid: String,
    /// The engine the slot was reserved on.
    pub eng: String,
    /// Organisation uuid.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub org: Option<String>,
    /// Single-use id.
    pub jti: String,
    /// Issued at, Unix s.
    pub iat: u64,
    /// Not before, Unix s.
    pub nbf: u64,
    /// Expiry of the connect, Unix s.
    pub exp: u64,
    /// Session language or `auto`.
    pub lang: String,
    /// Engines this session may use.
    pub engs: Vec<LiveEngineKind>,
    /// Hard duration limit, s.
    pub max_s: u32,
    /// Voiceprints allowed.
    pub vp: bool,
    /// How a HIGH match is shown.
    pub idp: IdentityDisplay,
    /// When captions are shown.
    pub txt: Captions,
    /// Fairness key (opaque).
    pub fk: String,
    /// The deployment's chosen offline Whisper model (an engine model id such as
    /// `whisper-small`): live Whisper decodes and identifies on it, and the streaming model loads
    /// only into room beside it. Absent: the engine's slot model.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub wm: Option<String>,
    /// The deployment's chosen Parakeet model when the files of this session's user run on
    /// Parakeet (ASR family `parakeet` or `auto`): its engine model id, or empty for the engine's
    /// default Parakeet model. Like `wm` it is kept on the card beside a streaming model, and a
    /// streaming session without room runs on it first. Absent: Whisper is the only file model.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub pm: Option<String>,
}

/// Why a token was refused (the socket closes 4003).
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum AuthError {
    /// Not a JWS this engine accepts: bad shape, algorithm, type, signature or claims.
    #[error("live token refused: {0}")]
    Invalid(&'static str),
    /// The header names a key id this engine does not hold.
    #[error("live token signed with an unknown key")]
    UnknownKey,
    /// Outside `nbf − leeway ..= exp + leeway`.
    #[error("live token expired or not yet valid")]
    Expired,
    /// Minted for another engine.
    #[error("live token is for another engine")]
    WrongEngine,
    /// The `jti` was used before.
    #[error("live token replayed")]
    Replayed,
    /// The `jti` store did not answer; refused (fail closed).
    #[error("live token store unavailable: {0}")]
    Store(String),
}

/// The public keys, by `kid`. Shared; [`Self::reload`] swaps the whole set.
#[derive(Debug, Default)]
pub struct KeySet {
    dir: PathBuf,
    keys: RwLock<Arc<HashMap<String, DecodingKey>>>,
}

/// A key directory that could not be read.
#[derive(Debug, thiserror::Error)]
#[error("live keys in {dir}: {source}")]
pub struct KeyDirError {
    dir: PathBuf,
    #[source]
    source: std::io::Error,
}

impl KeySet {
    /// Reads every `<kid>.pub.pem` in `dir`.
    ///
    /// # Errors
    ///
    /// [`KeyDirError`] when the directory cannot be listed.
    pub fn load(dir: &Path) -> Result<Self, KeyDirError> {
        let set = Self {
            dir: dir.to_owned(),
            keys: RwLock::default(),
        };
        set.reload()?;
        Ok(set)
    }

    /// Re-reads the directory; returns how many keys it holds now. A file that is not an
    /// Ed25519 public PEM is skipped with a warning, so one bad file never locks every user out.
    ///
    /// # Errors
    ///
    /// [`KeyDirError`] when the directory cannot be listed; the previous set stays.
    pub fn reload(&self) -> Result<usize, KeyDirError> {
        let err = |source| KeyDirError {
            dir: self.dir.clone(),
            source,
        };
        let mut keys = HashMap::new();
        for entry in std::fs::read_dir(&self.dir).map_err(err)? {
            let path = entry.map_err(err)?.path();
            let Some(kid) = path
                .file_name()
                .and_then(|n| n.to_str())
                .and_then(|n| n.strip_suffix(".pub.pem"))
            else {
                continue;
            };
            match std::fs::read(&path).map(|pem| DecodingKey::from_ed_pem(&pem)) {
                Ok(Ok(key)) => {
                    keys.insert(kid.to_owned(), key);
                }
                Ok(Err(e)) => {
                    tracing::warn!(path = %path.display(), error = %e, "live key skipped")
                }
                Err(e) => tracing::warn!(path = %path.display(), error = %e, "live key unreadable"),
            }
        }
        let n = keys.len();
        *self.keys.write().unwrap_or_else(PoisonError::into_inner) = Arc::new(keys);
        Ok(n)
    }

    fn get(&self, kid: &str) -> Option<DecodingKey> {
        self.keys
            .read()
            .unwrap_or_else(PoisonError::into_inner)
            .get(kid)
            .cloned()
    }
}

/// Verifies `token` for this engine (`engine_name`) at `now_unix_s`. Does not burn the `jti`.
///
/// # Errors
///
/// [`AuthError`] naming the first rule the token breaks.
pub fn verify(
    keys: &KeySet,
    token: &str,
    engine_name: &str,
    now_unix_s: u64,
) -> Result<LiveClaims, AuthError> {
    let header = jsonwebtoken::decode_header(token).map_err(|_| AuthError::Invalid("header"))?;
    if header.alg != Algorithm::EdDSA {
        return Err(AuthError::Invalid("alg"));
    }
    if header.typ.as_deref() != Some(TOKEN_TYPE) {
        return Err(AuthError::Invalid("typ"));
    }
    let kid = header.kid.ok_or(AuthError::UnknownKey)?;
    let key = keys.get(&kid).ok_or(AuthError::UnknownKey)?;
    let mut v = Validation::new(Algorithm::EdDSA);
    v.set_issuer(&[ISSUER]);
    v.set_audience(&[AUDIENCE]);
    v.set_required_spec_claims(&["iss", "aud", "sub", "exp", "nbf"]);
    // Time is checked below against the caller's clock, with this module's leeway.
    v.validate_exp = false;
    v.validate_nbf = false;
    let data = jsonwebtoken::decode::<LiveClaims>(token, &key, &v)
        .map_err(|_| AuthError::Invalid("signature or claims"))?;
    let c = data.claims;
    if c.exp.saturating_sub(c.iat) > MAX_LIFETIME_S {
        return Err(AuthError::Invalid("lifetime"));
    }
    if now_unix_s + LEEWAY_S < c.nbf || now_unix_s > c.exp + LEEWAY_S {
        return Err(AuthError::Expired);
    }
    if c.eng != engine_name {
        return Err(AuthError::WrongEngine);
    }
    Ok(c)
}

/// Remembers which token ids were used.
#[async_trait]
pub trait JtiStore: Send + Sync {
    /// Records `jti` as used. `Ok(true)` the first time, `Ok(false)` if it was used before.
    ///
    /// # Errors
    ///
    /// A message when the store cannot answer; the caller refuses the token.
    async fn burn(&self, jti: &str) -> Result<bool, String>;
}

/// Burns the token's `jti` in `store` (fail closed).
///
/// # Errors
///
/// [`AuthError::Replayed`] for a second use, [`AuthError::Store`] when the store fails.
pub async fn burn_once(store: &dyn JtiStore, claims: &LiveClaims) -> Result<(), AuthError> {
    match store.burn(&claims.jti).await {
        Ok(true) => Ok(()),
        Ok(false) => Err(AuthError::Replayed),
        Err(e) => Err(AuthError::Store(e)),
    }
}

/// The Redis store: `SET live:jti:<jti> 1 NX EX 120`. The connection is opened at the first
/// handshake (the engine starts without Redis) and then kept by redis' `ConnectionManager`,
/// which reconnects on its own; every call is bounded by `timeout`.
pub struct RedisJtiStore {
    client: redis::Client,
    conn: tokio::sync::OnceCell<redis::aio::ConnectionManager>,
    timeout: Duration,
}

/// Never prints the client: its connection info carries the Redis password.
impl std::fmt::Debug for RedisJtiStore {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("RedisJtiStore")
            .field("connected", &self.conn.initialized())
            .field("timeout", &self.timeout)
            .finish_non_exhaustive()
    }
}

impl RedisJtiStore {
    /// A store over `client`.
    #[must_use]
    pub fn new(client: redis::Client, timeout: Duration) -> Self {
        Self {
            client,
            conn: tokio::sync::OnceCell::new(),
            timeout,
        }
    }

    async fn conn(&self) -> redis::RedisResult<redis::aio::ConnectionManager> {
        let cfg = redis::aio::ConnectionManagerConfig::new()
            .set_connection_timeout(Some(self.timeout))
            .set_response_timeout(Some(self.timeout))
            .set_number_of_retries(1);
        self.conn
            .get_or_try_init(|| {
                redis::aio::ConnectionManager::new_with_config(self.client.clone(), cfg)
            })
            .await
            .cloned()
    }
}

#[async_trait]
impl JtiStore for RedisJtiStore {
    async fn burn(&self, jti: &str) -> Result<bool, String> {
        let cmd = redis::cmd("SET")
            .arg(format!("live:jti:{jti}"))
            .arg(1)
            .arg("NX")
            .arg("EX")
            .arg(JTI_TTL_S)
            .to_owned();
        let call = async {
            let mut conn = self.conn().await?;
            cmd.query_async::<Option<String>>(&mut conn).await
        };
        let reply = tokio::time::timeout(self.timeout, call)
            .await
            .map_err(|_| "timed out".to_owned())?
            .map_err(|e| e.to_string())?;
        Ok(reply.is_some())
    }
}
