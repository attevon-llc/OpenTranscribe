//! The session token of a simulated stream.
//!
//! - `local`: a compact JWS signed with a test key (`alg` `EdDSA`, Ed25519, RFC 8037; header
//!   `{alg, kid, typ: "ot-live+jwt"}`, claims as the engine's live token contract), for an engine
//!   started with the matching public key in its `live.keys_dir`. Only for engine-only runs
//!   against a fake control service; the signing is the compact serialisation of RFC 7515
//!   section 7.1 over `ed25519-dalek`, and the engine's verifier is the one that decides what
//!   is valid.
//! - `api`: a token minted by the application (`POST /api/live/sessions`), for runs through the
//!   whole product. The caller supplies the `Cookie` header of a logged-in test user; the backend's
//!   CSRF middleware (double-submit cookie) also needs that cookie's `csrf_token` echoed in an
//!   `X-CSRF-Token` header, as the SPA does, so it is sent from the same string.

use std::time::{SystemTime, UNIX_EPOCH};

use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use ed25519_dalek::pkcs8::DecodePrivateKey;
use ed25519_dalek::{Signer, SigningKey};
use serde_json::{Value, json};

/// Token lifetime the engine accepts (`exp - iat <= 60`).
pub const LIFETIME_S: u64 = 60;

/// What minting can go wrong with.
#[derive(Debug, thiserror::Error)]
pub enum MintError {
    /// The key file is not an Ed25519 PKCS#8 PEM.
    #[error("signing key: {0}")]
    Key(String),
    /// The API refused or could not be reached.
    #[error("api: {0}")]
    Api(String),
    /// The API refused the session because the user already holds as many unfinished sessions
    /// as the application allows (`409 live_session_cap`).
    #[error(
        "api: 409 live_session_cap: the test user already holds `live.max_sessions_per_user` \
         unfinished live sessions (a fresh stack allows 1); raise that system setting to at \
         least the number of sessions the run plays at once, or play fewer ({0})"
    )]
    SessionCap(String),
}

/// The `code` of a refusal the application's API answers as `{"detail": {"code", "message"}}`.
const SESSION_CAP: &str = "live_session_cap";

/// Parses an Ed25519 private key in PKCS#8 PEM.
///
/// # Errors
///
/// [`MintError::Key`] for anything else.
pub fn signing_key_from_pem(pem: &str) -> Result<SigningKey, MintError> {
    SigningKey::from_pkcs8_pem(pem).map_err(|e| MintError::Key(e.to_string()))
}

/// `kid` of a key: the first 16 hex of the SHA-256 of the public key DER
/// (the public file is keyed by it).
#[must_use]
pub fn kid(key: &SigningKey) -> String {
    use ed25519_dalek::pkcs8::EncodePublicKey;
    use sha2::{Digest, Sha256};
    let der = key
        .verifying_key()
        .to_public_key_der()
        .map(|d| d.as_bytes().to_vec());
    let digest = Sha256::digest(der.unwrap_or_default());
    digest.iter().take(8).fold(String::new(), |mut s, b| {
        s.push_str(&format!("{b:02x}"));
        s
    })
}

/// The engine instance name the shipped configuration gives (`live.engine_name`).
pub const DEFAULT_ENGINE_NAME: &str = "ot-engine";

/// What a locally minted token says about its session.
#[derive(Debug, Clone, Copy)]
pub struct LocalSession<'a> {
    /// Session id (`sid` and `fid`).
    pub sid: &'a str,
    /// The engine instance the token is for: the engine's `live.engine_name`, which it compares
    /// with the `eng` claim.
    pub engine_name: &'a str,
    /// The live engine kind asked for; it goes in `engs`, as the API mints it.
    pub engine: &'a str,
    /// Language requested.
    pub language: &'a str,
}

/// A signed token for `session`, valid for [`LIFETIME_S`] from `now_unix_s`.
#[must_use]
pub fn mint_local(key: &SigningKey, session: &LocalSession<'_>, now_unix_s: u64) -> String {
    let LocalSession {
        sid,
        engine_name,
        engine,
        language,
    } = *session;
    let header = json!({"alg": "EdDSA", "kid": kid(key), "typ": "ot-live+jwt"});
    let claims = json!({
        "iss": "opentranscribe-api", "aud": "ot-engine-live", "sub": "load-harness",
        "sid": sid, "fid": sid, "eng": engine_name, "jti": uuid::Uuid::new_v4().to_string(),
        "iat": now_unix_s, "nbf": now_unix_s, "exp": now_unix_s + LIFETIME_S,
        "lang": language, "engs": [engine], "max_s": 7200, "vp": false,
        "idp": "name_unconfirmed", "txt": "live", "fk": "load-harness",
    });
    let signing_input = format!("{}.{}", b64(&header), b64(&claims));
    let signature = key.sign(signing_input.as_bytes());
    format!(
        "{signing_input}.{}",
        URL_SAFE_NO_PAD.encode(signature.to_bytes())
    )
}

fn b64(value: &Value) -> String {
    URL_SAFE_NO_PAD.encode(value.to_string())
}

/// The current Unix time in seconds.
#[must_use]
pub fn now_unix_s() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs())
}

/// What `POST /api/live/sessions` answered, reduced to what a stream needs.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ApiSession {
    /// Full WebSocket URL (the API's path resolved against its origin).
    pub ws_url: String,
    /// The token.
    pub token: String,
}

/// Name of the double-submit cookie (`backend/app/core/cookie_names.py`).
const CSRF_COOKIE: &str = "csrf_token";

/// The value of the `csrf_token` entry of a `Cookie` header value, if present and non-empty.
#[must_use]
pub fn csrf_token(cookie: &str) -> Option<&str> {
    cookie
        .split(';')
        .filter_map(|pair| pair.trim().split_once('='))
        .find(|(name, value)| *name == CSRF_COOKIE && !value.is_empty())
        .map(|(_, value)| value)
}

/// The WebSocket URL a stream connects to: the API hands out the engine's route as a path
/// (`/engine/<id>/v1/live`, served by the same origin), which is resolved against `api_url` with
/// `http` becoming `ws` and `https` becoming `wss`. A full `ws://` or `wss://` URL is kept.
///
/// # Errors
///
/// [`MintError::Api`] when `api_url` is not an absolute `http(s)` URL or the path does not join.
pub fn absolute_ws_url(api_url: &str, ws_url: &str) -> Result<String, MintError> {
    if ws_url.starts_with("ws://") || ws_url.starts_with("wss://") {
        return Ok(ws_url.to_owned());
    }
    let mut origin = reqwest::Url::parse(api_url)
        .map_err(|e| MintError::Api(format!("api url {api_url:?}: {e}")))?;
    let scheme = match origin.scheme() {
        "http" => "ws",
        "https" => "wss",
        other => {
            return Err(MintError::Api(format!(
                "api url scheme {other:?} is not http(s)"
            )));
        }
    };
    origin
        .set_scheme(scheme)
        .map_err(|()| MintError::Api(format!("api url {api_url:?} cannot carry {scheme}")))?;
    origin
        .join(ws_url)
        .map(String::from)
        .map_err(|e| MintError::Api(format!("ws path {ws_url:?}: {e}")))
}

/// Opens a live session through the application's API.
///
/// # Errors
///
/// [`MintError::SessionCap`] when the user is at the application's session cap;
/// [`MintError::Api`] for another refusal (`403`, `409`, `503`) or a malformed answer.
pub async fn mint_api(
    api_url: &str,
    cookie: &str,
    language: &str,
    engine: &str,
) -> Result<ApiSession, MintError> {
    let body = json!({"language": language, "engine": engine, "voiceprint_consent": "declined"});
    let csrf = csrf_token(cookie).ok_or_else(|| {
        MintError::Api(format!(
            "the cookie has no {CSRF_COOKIE} entry: the API refuses a cookie-authenticated POST without it"
        ))
    })?;
    let response = reqwest::Client::new()
        .post(format!(
            "{}/api/live/sessions",
            api_url.trim_end_matches('/')
        ))
        .header("Cookie", cookie)
        .header("X-CSRF-Token", csrf)
        .timeout(std::time::Duration::from_secs(10))
        .json(&body)
        .send()
        .await
        .map_err(|e| MintError::Api(e.to_string()))?;
    let status = response.status();
    let reply: Value = response
        .json()
        .await
        .map_err(|e| MintError::Api(e.to_string()))?;
    if status.as_u16() == 409 && reply["detail"]["code"] == SESSION_CAP {
        let message = reply["detail"]["message"].as_str().unwrap_or_default();
        return Err(MintError::SessionCap(message.to_owned()));
    }
    if status.as_u16() != 201 {
        return Err(MintError::Api(format!("{status}: {reply}")));
    }
    let field = |name: &str| {
        reply[name]
            .as_str()
            .map(str::to_owned)
            .ok_or_else(|| MintError::Api(format!("answer has no {name}")))
    };
    Ok(ApiSession {
        ws_url: absolute_ws_url(api_url, &field("ws_url")?)?,
        token: field("token")?,
    })
}

#[cfg(test)]
mod tests {
    use ed25519_dalek::Verifier;

    use super::*;

    fn key() -> SigningKey {
        SigningKey::from_bytes(&[7_u8; 32])
    }

    #[test]
    fn the_token_is_a_compact_eddsa_jws_the_public_key_verifies() {
        let token = mint_local(
            &key(),
            &LocalSession {
                sid: "sid-1",
                engine_name: "ot-engine",
                engine: "parakeet",
                language: "en",
            },
            1_000,
        );
        let parts: Vec<&str> = token.split('.').collect();
        assert_eq!(parts.len(), 3);
        let header: Value =
            serde_json::from_slice(&URL_SAFE_NO_PAD.decode(parts[0]).unwrap_or_default())
                .unwrap_or_default();
        assert_eq!(header["alg"], "EdDSA");
        assert_eq!(header["typ"], "ot-live+jwt");
        assert_eq!(header["kid"], kid(&key()));
        let claims: Value =
            serde_json::from_slice(&URL_SAFE_NO_PAD.decode(parts[1]).unwrap_or_default())
                .unwrap_or_default();
        assert_eq!(claims["aud"], "ot-engine-live");
        assert_eq!(claims["sid"], "sid-1");
        // The engine compares `eng` with its own `live.engine_name`; the kind is in `engs`.
        assert_eq!(claims["eng"], "ot-engine");
        assert_eq!(claims["engs"], json!(["parakeet"]));
        assert_eq!(
            claims["exp"].as_u64().unwrap_or(0) - claims["iat"].as_u64().unwrap_or(0),
            LIFETIME_S
        );
        let signature = URL_SAFE_NO_PAD.decode(parts[2]).unwrap_or_default();
        let signature = ed25519_dalek::Signature::from_slice(&signature);
        let input = format!("{}.{}", parts[0], parts[1]);
        assert!(
            signature.is_ok_and(|s| key().verifying_key().verify(input.as_bytes(), &s).is_ok())
        );
    }

    #[test]
    fn a_pkcs8_pem_key_loads_and_anything_else_is_refused() {
        use ed25519_dalek::pkcs8::EncodePrivateKey;
        let pem = key().to_pkcs8_pem(ed25519_dalek::pkcs8::spki::der::pem::LineEnding::LF);
        let loaded =
            signing_key_from_pem(pem.as_deref().map_or("", String::as_str)).map(|k| k.to_bytes());
        assert_eq!(loaded.ok(), Some(key().to_bytes()));
        assert!(signing_key_from_pem("not a key").is_err());
    }

    #[test]
    fn every_token_has_its_own_jti_and_kid_is_sixteen_hex() {
        let session = LocalSession {
            sid: "s",
            engine_name: "n",
            engine: "e",
            language: "en",
        };
        let a = mint_local(&key(), &session, 1);
        let b = mint_local(&key(), &session, 1);
        assert_ne!(a, b);
        assert_eq!(kid(&key()).len(), 16);
    }

    #[test]
    fn csrf_token_is_read_from_the_cookie_header() {
        assert_eq!(csrf_token("access_token=a; csrf_token=xyz"), Some("xyz"));
        assert_eq!(csrf_token("access_token=a"), None);
        assert_eq!(csrf_token("csrf_token="), None);
        assert_eq!(csrf_token("x_csrf_token=n"), None);
    }

    /// A stand-in for `CSRFMiddleware`: 403 unless `X-CSRF-Token` equals the cookie's token.
    async fn fake_sessions(headers: axum::http::HeaderMap) -> (axum::http::StatusCode, String) {
        let cookie = headers
            .get("cookie")
            .and_then(|v| v.to_str().ok())
            .unwrap_or("");
        let header = headers.get("x-csrf-token").and_then(|v| v.to_str().ok());
        if csrf_token(cookie).is_none() || csrf_token(cookie) != header {
            return (
                axum::http::StatusCode::FORBIDDEN,
                r#"{"detail":"CSRF token missing or invalid"}"#.into(),
            );
        }
        (
            axum::http::StatusCode::CREATED,
            r#"{"ws_url":"ws://e/v1/live","token":"t"}"#.into(),
        )
    }

    async fn serve() -> String {
        let app =
            axum::Router::new().route("/api/live/sessions", axum::routing::post(fake_sessions));
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move { axum::serve(listener, app).await });
        format!("http://{addr}")
    }

    #[tokio::test]
    async fn mint_api_echoes_the_csrf_cookie_in_the_header() {
        let url = serve().await;
        let session = mint_api(&url, "access_token=a; csrf_token=xyz", "en", "parakeet")
            .await
            .unwrap();
        assert_eq!(session.token, "t");
    }

    #[test]
    fn a_relative_ws_path_is_resolved_against_the_api_origin() {
        let resolve = absolute_ws_url;
        assert_eq!(
            resolve("http://host:5174", "/engine/e1/v1/live")
                .ok()
                .as_deref(),
            Some("ws://host:5174/engine/e1/v1/live")
        );
        assert_eq!(
            resolve("https://ot.example/", "/engine/e1/v1/live")
                .ok()
                .as_deref(),
            Some("wss://ot.example/engine/e1/v1/live")
        );
        // A full URL is the engine's own and is kept as is.
        assert_eq!(
            resolve("http://host:5174", "ws://engine:8710/v1/live")
                .ok()
                .as_deref(),
            Some("ws://engine:8710/v1/live")
        );
        assert!(resolve("not a url", "/engine/e1/v1/live").is_err());
    }

    #[tokio::test]
    async fn mint_api_returns_an_absolute_ws_url_for_a_relative_path() {
        let app = axum::Router::new().route(
            "/api/live/sessions",
            axum::routing::post(|| async {
                (
                    axum::http::StatusCode::CREATED,
                    r#"{"ws_url":"/engine/e1/v1/live","token":"t"}"#,
                )
            }),
        );
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move { axum::serve(listener, app).await });
        let session = mint_api(
            &format!("http://{addr}"),
            "access_token=a; csrf_token=xyz",
            "en",
            "parakeet",
        )
        .await
        .unwrap();
        assert_eq!(session.ws_url, format!("ws://{addr}/engine/e1/v1/live"));
    }

    /// A refusal at the user's session cap names the setting and how to raise it; another 409
    /// stays a plain refusal.
    #[tokio::test]
    async fn mint_api_names_the_session_cap_setting_on_a_cap_refusal() {
        let app = axum::Router::new().route(
            "/api/live/sessions",
            axum::routing::post(|body: String| async move {
                let code = if body.contains("whisper") {
                    "live_session_cap"
                } else {
                    "other"
                };
                (
                    axum::http::StatusCode::CONFLICT,
                    json!({"detail": {"code": code, "message": "at the cap"}}).to_string(),
                )
            }),
        );
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move { axum::serve(listener, app).await });
        let url = format!("http://{addr}");
        let cookie = "access_token=a; csrf_token=xyz";
        let capped = mint_api(&url, cookie, "en", "whisper").await.unwrap_err();
        assert!(matches!(capped, MintError::SessionCap(_)), "{capped}");
        let text = capped.to_string();
        assert!(text.contains("live.max_sessions_per_user"), "{text}");
        assert!(text.contains("at the cap"), "{text}");
        let other = mint_api(&url, cookie, "en", "parakeet").await.unwrap_err();
        assert!(matches!(other, MintError::Api(_)), "{other}");
    }

    #[tokio::test]
    async fn mint_api_names_the_missing_csrf_cookie_instead_of_a_bare_403() {
        let url = serve().await;
        let err = mint_api(&url, "access_token=a", "en", "parakeet")
            .await
            .unwrap_err();
        assert!(err.to_string().contains("csrf_token"));
    }
}
