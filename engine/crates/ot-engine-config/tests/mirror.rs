//! `[mirror]`: off by default, and a configured mirror names everything it needs.

use ot_engine_config::{LoadInputs, MapEnv, load};

fn load_env(pairs: &[(&str, &str)]) -> Result<ot_engine_config::Loaded, String> {
    let env = MapEnv(
        pairs
            .iter()
            .map(|(k, v)| ((*k).to_owned(), (*v).to_owned()))
            .collect(),
    );
    load(&LoadInputs {
        operator_file: None,
        env: &env,
        gpu: None,
    })
    .map_err(|e| e.to_string())
}

const CONFIGURED: [(&str, &str); 5] = [
    ("OT_ENGINE__MIRROR__ENDPOINT", "http://minio:9000"),
    ("OT_ENGINE__MIRROR__BUCKET", "ot-mirror"),
    (
        "OT_ENGINE__MIRROR__ACCESS_KEY_FILE",
        "/run/mirror/access_key",
    ),
    (
        "OT_ENGINE__MIRROR__SECRET_KEY_FILE",
        "/run/mirror/secret_key",
    ),
    ("OT_ENGINE__MIRROR__ALLOW_HTTP", "true"),
];

#[test]
fn the_mirror_is_off_by_default() {
    let loaded = load_env(&[]).unwrap();
    assert!(!loaded.config.mirror.enabled());
}

#[test]
fn a_configured_mirror_loads_from_the_environment() {
    let loaded = load_env(&CONFIGURED).unwrap();
    let m = &loaded.config.mirror;
    assert!(m.enabled());
    assert_eq!(
        (
            m.bucket.as_str(),
            m.models_prefix.as_str(),
            m.kernel_cache_prefix.as_str()
        ),
        ("ot-mirror", "models", "kernel-cache")
    );
    assert!(!m.publish_kernel_cache, "publishing is opt-in");
}

#[test]
fn a_mirror_without_its_bucket_or_credentials_is_refused() {
    for missing in [
        "OT_ENGINE__MIRROR__BUCKET",
        "OT_ENGINE__MIRROR__ACCESS_KEY_FILE",
        "OT_ENGINE__MIRROR__SECRET_KEY_FILE",
    ] {
        let pairs: Vec<_> = CONFIGURED
            .iter()
            .copied()
            .filter(|(k, _)| *k != missing)
            .collect();
        let err = load_env(&pairs).unwrap_err();
        let key = missing
            .trim_start_matches("OT_ENGINE__")
            .replace("__", ".")
            .to_lowercase();
        assert!(err.contains(&key), "{missing}: {err}");
    }
}

#[test]
fn a_prefix_that_is_not_a_relative_key_is_refused() {
    for bad in ["../models", "/models", "models/", "a//b"] {
        let mut pairs = CONFIGURED.to_vec();
        pairs.push(("OT_ENGINE__MIRROR__MODELS_PREFIX", bad));
        let err = load_env(&pairs).unwrap_err();
        assert!(err.contains("mirror.models_prefix"), "{bad}: {err}");
    }
}
