//! The session token of a simulated stream.
//!
//! - `local`: a compact JWS signed with a test key (`alg` `EdDSA`, Ed25519, RFC 8037; header
//!   `{alg, kid, typ: "ot-live+jwt"}`, claims as plan section 3.3), for an engine started with the
//!   matching public key in its `live.keys_dir`. Only for engine-only runs against a fake control
//!   service; the signing is the compact serialisation of RFC 7515 section 7.1 over
//!   `ed25519-dalek`, and the engine's verifier is the one that decides what is valid.
//! - `api`: a token minted by the application (`POST /api/live/sessions`), for runs through the
//!   whole product. The caller supplies the `Cookie` header of a logged-in test user.

use std::time::{SystemTime, UNIX_EPOCH};

use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use ed25519_dalek::pkcs8::DecodePrivateKey;
use ed25519_dalek::{Signer, SigningKey};
use serde_json::{Value, json};

/// Token lifetime the engine accepts (plan section 3.3: `exp - iat <= 60`).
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
}

/// Parses an Ed25519 private key in PKCS#8 PEM.
///
/// # Errors
///
/// [`MintError::Key`] for anything else.
pub fn signing_key_from_pem(pem: &str) -> Result<SigningKey, MintError> {
    SigningKey::from_pkcs8_pem(pem).map_err(|e| MintError::Key(e.to_string()))
}

/// `kid` of a key: the first 16 hex of the SHA-256 of the public key DER (plan section 3.3 keys
/// the public file by it).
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

/// A signed token for session `sid`, valid for [`LIFETIME_S`] from `now_unix_s`.
#[must_use]
pub fn mint_local(
    key: &SigningKey,
    sid: &str,
    engine: &str,
    language: &str,
    now_unix_s: u64,
) -> String {
    let header = json!({"alg": "EdDSA", "kid": kid(key), "typ": "ot-live+jwt"});
    let claims = json!({
        "iss": "opentranscribe-api", "aud": "ot-engine-live", "sub": "load-harness",
        "sid": sid, "fid": sid, "eng": engine, "jti": uuid::Uuid::new_v4().to_string(),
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
    /// Full WebSocket URL.
    pub ws_url: String,
    /// The token.
    pub token: String,
}

/// Opens a live session through the application's API.
///
/// # Errors
///
/// [`MintError::Api`] for a refusal (`403`, `409`, `503`) or a malformed answer.
pub async fn mint_api(
    api_url: &str,
    cookie: &str,
    language: &str,
    engine: &str,
) -> Result<ApiSession, MintError> {
    let body = json!({"language": language, "engine": engine, "voiceprint_consent": "declined"});
    let response = reqwest::Client::new()
        .post(format!(
            "{}/api/live/sessions",
            api_url.trim_end_matches('/')
        ))
        .header("Cookie", cookie)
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
        ws_url: field("ws_url")?,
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
        let token = mint_local(&key(), "sid-1", "parakeet", "en", 1_000);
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
        let a = mint_local(&key(), "s", "e", "en", 1);
        let b = mint_local(&key(), "s", "e", "en", 1);
        assert_ne!(a, b);
        assert_eq!(kid(&key()).len(), 16);
    }
}
