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

/// The lite image and every host without a card resolve the `cpu` profile, and the Text encoders
/// must then run on the native CPU backend (RF-E6) rather than ask for a card that is not there.
#[test]
fn the_cpu_profile_runs_the_text_encoders_on_the_cpu() {
    let loaded = load_with(None, &MapEnv::default()).unwrap();
    assert_eq!(loaded.profile, "cpu");
    assert_eq!(loaded.config.text.device, ot_engine_config::TextDevice::Cpu);
}

#[test]
fn the_live_defaults_are_the_references_constants() {
    let live = load_with(None, &MapEnv::default()).unwrap().config.live;
    assert_eq!(live.redecode.hop_ms, 1000);
    assert!((live.redecode.preroll_s - 0.3).abs() < f64::EPSILON);
    assert!((live.redecode.trim_buffer_s - 15.0).abs() < f64::EPSILON);
    assert_eq!(live.redecode.prompt_chars, 200);
    assert!((live.endpoint.threshold - 0.5).abs() < f64::EPSILON);
    assert!((live.endpoint.neg_threshold - 0.35).abs() < f64::EPSILON);
    assert_eq!(live.endpoint.redecode.min_silence_ms, 600);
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

/// The shipped compose turns the live archive on with these variables, credentials as file paths
/// (the minio-init volume), never as values: they load and validate on every profile.
#[test]
fn the_live_archive_is_configured_from_the_environment_with_credential_files() {
    let env = MapEnv::new([
        ("OT_ENGINE__LIVE__ARCHIVE__ENDPOINT", "http://minio:9000"),
        ("OT_ENGINE__LIVE__ARCHIVE__BUCKET", "opentranscribe"),
        (
            "OT_ENGINE__LIVE__ARCHIVE__ACCESS_KEY_FILE",
            "/run/ot-engine-archive/access_key",
        ),
        (
            "OT_ENGINE__LIVE__ARCHIVE__SECRET_KEY_FILE",
            "/run/ot-engine-archive/secret_key",
        ),
    ]);
    let archive = load_with(None, &env).unwrap().config.live.archive;
    assert!(archive.enabled());
    assert_eq!(archive.bucket, "opentranscribe");
    assert_eq!(archive.access_key_file, "/run/ot-engine-archive/access_key");
    assert_eq!(archive.secret_key_file, "/run/ot-engine-archive/secret_key");
    assert!(archive.allow_http, "the in-network MinIO is plain http");
}

#[test]
fn private_networks_are_refused_unless_the_deployment_allows_them() {
    let refused = load_with(None, &MapEnv::default()).unwrap().config;
    assert!(!refused.decode.allow_private_networks);
    let env = MapEnv::new([("OT_ENGINE__DECODE__ALLOW_PRIVATE_NETWORKS", "true")]);
    let allowed = load_with(None, &env).unwrap().config;
    assert!(allowed.decode.allow_private_networks);
}

/// The product refuses no card of its own: which cards a host keeps for other work is that
/// host's configuration (`./opentr.sh` names them from `OT_FORBIDDEN_GPUS` on the development
/// host), so a host with one card opens it.
#[test]
fn card_keys_default_to_no_declaration_and_no_forbidden_card() {
    let gpu = load_with(None, &MapEnv::default()).unwrap().config.gpu;
    assert_eq!(gpu.declared, "");
    assert!(gpu.forbidden.is_empty(), "{:?}", gpu.forbidden);
}

#[test]
fn card_keys_take_pci_bus_ids_from_the_operator_file_and_the_environment() {
    let f =
        operator("[gpu]\ndeclared = \"00000000:04:00.0\"\nforbidden = [\"00000000:03:00.0\"]\n");
    let gpu = load_with(Some(&f), &MapEnv::default()).unwrap().config.gpu;
    assert_eq!(gpu.declared, "00000000:04:00.0");
    assert_eq!(gpu.forbidden, ["00000000:03:00.0"]);
    // The overlay exports these unquoted: the environment layer must keep them strings.
    let env = MapEnv::new([
        ("OT_ENGINE__GPU__DECLARED", "00000000:84:00.0"),
        (
            "OT_ENGINE__GPU__FORBIDDEN",
            "[\"00000000:03:00.0\",\"GPU-2ca96ee7-c611-0ddb-8797-36b18f42f6d5\"]",
        ),
    ]);
    let gpu = load_with(Some(&f), &env).unwrap().config.gpu;
    assert_eq!(gpu.declared, "00000000:84:00.0");
    assert_eq!(
        gpu.forbidden,
        [
            "00000000:03:00.0",
            "GPU-2ca96ee7-c611-0ddb-8797-36b18f42f6d5"
        ]
    );
}

#[test]
fn the_window_rule_is_spelt_as_documented() {
    use ot_engine_config::{Resolvable, WindowRule};
    for (spelt, rule) in [
        ("tile_to_10s", WindowRule::TileTo10s),
        ("native_length", WindowRule::NativeLength),
    ] {
        let f = operator(&format!(
            "[models.speakrs-community1.embed]\nwindow_rule = \"{spelt}\"\n"
        ));
        let c = load_with(Some(&f), &MapEnv::default()).unwrap().config;
        assert_eq!(
            c.models.speakrs_community1.embed.window_rule,
            Resolvable::Value(rule)
        );
    }
}

#[test]
fn a_malformed_env_value_names_the_variable() {
    let env = MapEnv::new([("OT_ENGINE__GPU__PCM_ARENA_MB", "lots")]);
    let text = issues(&load_with(None, &env).unwrap_err());
    assert!(text.contains("OT_ENGINE__GPU__PCM_ARENA_MB"), "{text}");
    assert!(text.contains("gpu.pcm_arena_mb"), "{text}");
}

// figment 0.10.19 `value/escape.rs` slices a quoted value at a CHAR index used as a BYTE index, so
// a non-ASCII character before a backslash panics (or silently drops text). The loader must turn
// that operator input into an error naming the variable. Found by `props.rs`.
#[test]
fn a_quoted_env_value_with_non_ascii_before_an_escape_is_an_error_not_a_panic() {
    let env = MapEnv::new([("OT_ENGINE__GPU__PROFILE", "\"\u{a1}\\a\"")]);
    let text = issues(&load_with(None, &env).unwrap_err());
    assert!(text.contains("OT_ENGINE__GPU__PROFILE"), "{text}");
    assert!(text.contains("non-ASCII"), "{text}");
}

#[test]
fn the_proptest_counterexample_is_an_error_not_a_panic() {
    let env = MapEnv::new([("OT_ENGINE___", "\"\u{a1}\\a\"")]);
    assert!(load_with(None, &env).is_err());
}

#[test]
fn an_ascii_escape_in_a_quoted_env_value_still_parses() {
    let env = MapEnv::new([("OT_ENGINE__DECODE__ALLOWED_HOSTS", "[\"a\\tb\"]")]);
    let c = load_with(None, &env).unwrap().config;
    assert_eq!(c.decode.allowed_hosts, ["a\tb"]);
}

#[test]
fn non_ascii_without_a_backslash_is_accepted_as_before() {
    let env = MapEnv::new([("OT_ENGINE__DECODE__ALLOWED_HOSTS", "[\"h\u{e9}.example\"]")]);
    let c = load_with(None, &env).unwrap().config;
    assert_eq!(c.decode.allowed_hosts, ["h\u{e9}.example"]);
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

#[test]
fn text_roles_default_to_all_and_take_a_role_list_from_the_environment() {
    use ot_engine_config::TextRole;
    let c = load_with(None, &MapEnv::default()).unwrap().config;
    assert_eq!(c.text.roles, [TextRole::All]);
    let env = MapEnv::new([("OT_ENGINE__TEXT__ROLES", "[\"text.embed\"]")]);
    let c = load_with(None, &env).unwrap().config;
    assert_eq!(c.text.roles, [TextRole::Embed]);
    let env = MapEnv::new([("OT_ENGINE__TEXT__ROLES", "[\"text.embedder\"]")]);
    let e = load_with(None, &env).unwrap_err();
    assert!(issues(&e).contains("text.embedder"), "{}", issues(&e));
}
