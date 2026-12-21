//! The live token check (§4.4 `auth`): every refusal, key reload, single use.

use base64::Engine as _;
use jsonwebtoken::{Algorithm, EncodingKey, Header};
use ot_engine_live::auth::{self, AuthError, KeySet, LiveClaims, TOKEN_TYPE};

use crate::common::{ENGINE, MemJti, TestKey, claims, now_s};

fn keys_with(keys: &[&TestKey]) -> (KeySet, tempfile::TempDir) {
    let dir = tempfile::tempdir().unwrap();
    for k in keys {
        k.write_public(dir.path()).unwrap();
    }
    (KeySet::load(dir.path()).unwrap(), dir)
}

fn check(keys: &KeySet, token: &str) -> Result<LiveClaims, AuthError> {
    auth::verify(keys, token, ENGINE, now_s())
}

fn b64(json: &str) -> String {
    base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(json)
}

#[test]
fn a_valid_token_is_accepted() {
    let k = TestKey::new("k1", 1);
    let (keys, _d) = keys_with(&[&k]);
    let c = claims();
    assert_eq!(check(&keys, &k.sign(&c).unwrap()), Ok(c));
}

/// The token names the deployment's chosen offline Whisper model (`wm`); a token without it (a
/// tool's mint) is still accepted, the session then runs on the engine's own model.
#[test]
fn the_chosen_whisper_model_is_read_from_the_token_and_may_be_absent() {
    let k = TestKey::new("k1", 1);
    let (keys, _d) = keys_with(&[&k]);
    let named = LiveClaims {
        wm: Some("whisper-small".into()),
        ..claims()
    };
    let read = check(&keys, &k.sign(&named).unwrap()).unwrap();
    assert_eq!(read.wm.as_deref(), Some("whisper-small"));
    assert_eq!(check(&keys, &k.sign(&claims()).unwrap()).unwrap().wm, None);
}

#[test]
fn expired_and_not_yet_valid_tokens_are_refused() {
    let k = TestKey::new("k1", 1);
    let (keys, _d) = keys_with(&[&k]);
    let mut c = claims();
    c.iat -= 70;
    c.nbf -= 70;
    c.exp -= 70;
    assert_eq!(check(&keys, &k.sign(&c).unwrap()), Err(AuthError::Expired));
    let mut c = claims();
    c.nbf += 30;
    c.iat += 30;
    c.exp += 30;
    assert_eq!(check(&keys, &k.sign(&c).unwrap()), Err(AuthError::Expired));
    // Inside the 5 s leeway.
    let mut c = claims();
    c.iat -= 63;
    c.nbf -= 63;
    c.exp -= 63;
    assert!(check(&keys, &k.sign(&c).unwrap()).is_ok());
}

#[test]
fn wrong_audience_lifetime_or_engine_is_refused() {
    let k = TestKey::new("k1", 1);
    let (keys, _d) = keys_with(&[&k]);
    let mut c = claims();
    c.aud = "opentranscribe-api".into();
    assert!(matches!(
        check(&keys, &k.sign(&c).unwrap()),
        Err(AuthError::Invalid(_))
    ));
    let mut c = claims();
    c.exp = c.iat + 61;
    assert!(matches!(
        check(&keys, &k.sign(&c).unwrap()),
        Err(AuthError::Invalid(_))
    ));
    let mut c = claims();
    c.eng = "engine-2".into();
    assert_eq!(
        check(&keys, &k.sign(&c).unwrap()),
        Err(AuthError::WrongEngine)
    );
}

#[test]
fn wrong_typ_alg_none_and_hs256_with_the_public_key_are_refused() {
    let k = TestKey::new("k1", 1);
    let (keys, _d) = keys_with(&[&k]);
    let c = claims();
    assert_eq!(
        check(&keys, &k.sign_typ("JWT", &c).unwrap()),
        Err(AuthError::Invalid("typ"))
    );
    let payload = b64(&serde_json::to_string(&c).unwrap());
    let none = format!(
        "{}.{payload}.",
        b64(&format!(
            r#"{{"alg":"none","typ":"{TOKEN_TYPE}","kid":"k1"}}"#
        ))
    );
    assert!(matches!(check(&keys, &none), Err(AuthError::Invalid(_))));
    let mut hs = Header::new(Algorithm::HS256);
    hs.kid = Some("k1".into());
    hs.typ = Some(TOKEN_TYPE.into());
    let forged = jsonwebtoken::encode(
        &hs,
        &c,
        &EncodingKey::from_secret(k.public_pem().as_bytes()).unwrap(),
    )
    .unwrap();
    assert!(matches!(check(&keys, &forged), Err(AuthError::Invalid(_))));
}

#[test]
fn an_unknown_kid_or_another_key_is_refused_and_a_new_key_works_after_reload() {
    let k1 = TestKey::new("k1", 1);
    let k2 = TestKey::new("k2", 2);
    let (keys, dir) = keys_with(&[&k1]);
    let c = claims();
    assert_eq!(
        check(&keys, &k2.sign(&c).unwrap()),
        Err(AuthError::UnknownKey)
    );
    // Signed by k2 but claiming k1's id.
    let impostor = TestKey::new("k1", 2);
    assert!(matches!(
        check(&keys, &impostor.sign(&c).unwrap()),
        Err(AuthError::Invalid(_))
    ));
    k2.write_public(dir.path()).unwrap();
    assert_eq!(keys.reload().unwrap(), 2);
    assert_eq!(check(&keys, &k2.sign(&c).unwrap()), Ok(c));
}

#[tokio::test]
async fn a_replayed_jti_and_a_failing_store_are_refused() {
    let store = MemJti::default();
    let c = claims();
    assert_eq!(auth::burn_once(&store, &c).await, Ok(()));
    assert_eq!(auth::burn_once(&store, &c).await, Err(AuthError::Replayed));
    let down = MemJti::down();
    assert!(matches!(
        auth::burn_once(&down, &claims()).await,
        Err(AuthError::Store(_))
    ));
}
