//! `[fleet]`: off by default, and a record is only written with a reachable URL and a Redis.

#![expect(
    clippy::unwrap_used,
    reason = "the temp-file helper; a failure there is a failed test"
)]

use std::io::Write;

use ot_engine_config::{LoadInputs, MapEnv, check_file, load};
use tempfile::NamedTempFile;

fn operator(text: &str) -> NamedTempFile {
    let mut f = NamedTempFile::new().unwrap();
    f.write_all(text.as_bytes()).unwrap();
    f
}

#[test]
fn the_default_advertises_nothing() {
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::new([]),
        gpu: None,
    })
    .unwrap();
    assert!(!loaded.config.fleet.advertised());
    assert_eq!(loaded.config.fleet.heartbeat_ttl_s, 15);
}

#[test]
fn the_compose_overlay_sets_the_record_from_the_environment() {
    let loaded = load(&LoadInputs {
        operator_file: None,
        env: &MapEnv::new([
            ("OT_ENGINE__FLEET__ADVERTISE_URL", "http://ot-engine-b:8710"),
            ("OT_ENGINE__FLEET__FAMILY", "cuda-rtx30"),
        ]),
        gpu: None,
    })
    .unwrap();
    assert!(loaded.config.fleet.advertised());
    assert_eq!(loaded.config.fleet.advertise_url, "http://ot-engine-b:8710");
    assert_eq!(loaded.config.fleet.family, "cuda-rtx30");
}

#[test]
fn a_record_needs_a_url_with_a_host_a_short_ttl_and_a_redis() {
    for (text, key) in [
        ("[fleet]\nheartbeat_ttl_s = 1\n", "fleet.heartbeat_ttl_s"),
        ("[fleet]\nheartbeat_ttl_s = 3600\n", "fleet.heartbeat_ttl_s"),
        (
            "[fleet]\nadvertise_url = \"ot-engine-b:8710\"\n",
            "fleet.advertise_url",
        ),
        (
            "[fleet]\nadvertise_url = \"http://\"\n",
            "fleet.advertise_url",
        ),
        ("[fleet]\nfamily = \"CUDA rtx30\"\n", "fleet.family"),
        // Live off, so only the fleet rule can name live.redis_url.
        (
            "[fleet]\nadvertise_url = \"http://ot-engine-b:8710\"\n[live]\nredis_url = \"\"\n\
             [live.max_redecode_sessions]\nparakeet = 0\nwhisper = 0\n",
            "live.redis_url",
        ),
    ] {
        let f = operator(text);
        let err = check_file(f.path()).unwrap_err();
        assert!(
            err.issues().iter().any(|i| i.key_path == key),
            "{text}: {err}"
        );
    }
}

#[test]
fn an_advertised_engine_with_a_redis_passes() {
    let f = operator("[fleet]\nadvertise_url = \"http://ot-engine-b:8710\"\nfamily = \"cpu\"\n");
    check_file(f.path()).unwrap();
}
