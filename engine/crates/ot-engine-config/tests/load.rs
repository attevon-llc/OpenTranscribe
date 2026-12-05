//! Loading: strict keys, precedence, environment overrides.

#![expect(
    clippy::unwrap_used,
    reason = "the temp-file helper; a failure there is a failed test"
)]

use std::io::Write;

use ot_engine_config::{ConfigError, LoadInputs, MapEnv, load};
use tempfile::NamedTempFile;

fn operator(text: &str) -> NamedTempFile {
    let mut f = NamedTempFile::new().unwrap();
    f.write_all(text.as_bytes()).unwrap();
    f
}

fn load_with(
    file: Option<&NamedTempFile>,
    env: &MapEnv,
) -> Result<ot_engine_config::Loaded, ConfigError> {
    load(&LoadInputs {
        operator_file: file.map(NamedTempFile::path),
        env,
        gpu: None,
    })
}

fn issues(e: &ConfigError) -> String {
    e.to_string()
}

#[test]
fn defaults_alone_load_on_cpu() {
    let loaded = load_with(None, &MapEnv::default()).unwrap();
    assert_eq!(loaded.profile, "cpu");
    assert_eq!(loaded.config.gpu.profile, "cpu");
    assert_eq!(
        loaded.sources,
        ["built-in defaults", "profile cpu", "environment"]
    );
}

#[test]
fn unknown_key_is_rejected_at_the_top_level() {
    let f = operator("surprise = 1\n");
    let err = load_with(Some(&f), &MapEnv::default()).unwrap_err();
    let text = issues(&err);
    assert!(text.contains("unknown field: found `surprise`"), "{text}");
    assert!(text.contains("operator file"), "{text}");
}

#[test]
fn unknown_key_is_rejected_inside_a_nested_table() {
    let f = operator("[gpu]\nheadroom_mbb = 500\n");
    let err = load_with(Some(&f), &MapEnv::default()).unwrap_err();
    let text = issues(&err);
    assert!(
        text.contains("unknown field: found `headroom_mbb`"),
        "{text}"
    );
    assert!(text.contains("gpu"), "{text}");
}

#[test]
fn misspelt_model_id_is_rejected() {
    let f = operator("[models.speakrs-community2]\nresidency = \"lazy\"\n");
    let err = load_with(Some(&f), &MapEnv::default()).unwrap_err();
    assert!(
        issues(&err).contains("unknown field: found `speakrs-community2`"),
        "{err}"
    );
}

#[test]
fn operator_file_beats_the_profile_and_env_beats_the_file() {
    let f = operator("[server]\nresult_ttl_s = 100\n[shutdown]\ndrain_s = 10\n");
    let env = MapEnv::new([("OT_ENGINE__SERVER__RESULT_TTL_S", "60")]);
    let loaded = load_with(Some(&f), &env).unwrap();
    assert_eq!(loaded.config.server.result_ttl_s, 60);
    assert_eq!(loaded.config.shutdown.drain_s, 10);
}

#[test]
fn env_override_parses_nested_keys() {
    let env = MapEnv::new([
        ("OT_ENGINE__ADMISSION__LOAD_WAIT_S", "45"),
        ("OT_ENGINE__SERVER__RESULT_TTL_S", "60"),
        ("OT_ENGINE__PIPELINE__EDGES__DIAR_POST", "7"),
        ("OT_ENGINE__DECODE__ALLOWED_HOSTS", "[\"a.example\"]"),
        ("UNRELATED", "x"),
    ]);
    let c = load_with(None, &env).unwrap().config;
    assert_eq!(c.admission.load_wait_s, 45);
    assert_eq!(c.server.result_ttl_s, 60);
    assert_eq!(c.pipeline.edges.diar_post, 7);
    assert_eq!(c.decode.allowed_hosts, ["a.example"]);
}

#[test]
fn a_malformed_env_value_names_the_variable() {
    let env = MapEnv::new([("OT_ENGINE__GPU__PCM_ARENA_MB", "lots")]);
    let text = issues(&load_with(None, &env).unwrap_err());
    assert!(text.contains("OT_ENGINE__GPU__PCM_ARENA_MB"), "{text}");
    assert!(text.contains("gpu.pcm_arena_mb"), "{text}");
}

#[test]
fn a_misspelt_env_key_is_rejected_not_ignored() {
    let env = MapEnv::new([("OT_ENGINE__GPU__PCM_ARENAA_MB", "5")]);
    assert!(
        issues(&load_with(None, &env).unwrap_err())
            .contains("unknown field: found `pcm_arenaa_mb`")
    );
}

#[test]
fn env_cannot_address_model_tables() {
    let env = MapEnv::new([("OT_ENGINE__MODELS__SPEAKRS_COMMUNITY1__GRAPHS", "false")]);
    let text = issues(&load_with(None, &env).unwrap_err());
    assert!(text.contains("operator file"), "{text}");
    assert!(
        text.contains("OT_ENGINE__MODELS__SPEAKRS_COMMUNITY1__GRAPHS"),
        "{text}"
    );
}

#[test]
fn a_missing_operator_file_is_an_io_error() {
    let err = load(&LoadInputs {
        operator_file: Some(std::path::Path::new("/nonexistent/engine.toml")),
        env: &MapEnv::default(),
        gpu: None,
    })
    .unwrap_err();
    assert!(matches!(err, ConfigError::Io { .. }));
}

#[test]
fn toml_syntax_errors_name_the_file() {
    let f = operator("[gpu\n");
    assert!(
        issues(&load_with(Some(&f), &MapEnv::default()).unwrap_err()).contains("operator file")
    );
}
