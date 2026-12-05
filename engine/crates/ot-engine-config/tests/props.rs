//! Properties: precedence, hash stability, the loader never panics.

#![expect(
    clippy::unwrap_used,
    reason = "the temp-file helper; a failure there is a failed test"
)]

use std::io::Write;

use ot_engine_config::{LoadInputs, MapEnv, check_file, load, sha256};
use proptest::prelude::*;
use tempfile::NamedTempFile;

fn operator(text: &str) -> NamedTempFile {
    let mut f = NamedTempFile::new().unwrap();
    f.write_all(text.as_bytes()).unwrap();
    f
}

proptest! {
    // Defaults hold 1000; the file and the environment each may set the key.
    #[test]
    fn highest_layer_wins(file in proptest::option::of(100u64..60_000), env in proptest::option::of(100u64..60_000)) {
        let f = operator(&file.map(|v| format!("[observability]\nnvml_sample_ms = {v}\n")).unwrap_or_default());
        let env_map = env.map(|v| MapEnv::new([("OT_ENGINE__OBSERVABILITY__NVML_SAMPLE_MS", &v.to_string())])).unwrap_or_default();
        let loaded = load(&LoadInputs { operator_file: Some(f.path()), env: &env_map, gpu: None }).unwrap();
        prop_assert_eq!(loaded.config.observability.nvml_sample_ms, env.or(file).unwrap_or(1000));
    }

    #[test]
    fn hash_changes_with_any_value(ttl in 1u64..86_400, other in 1u64..86_400) {
        let a = check_file(operator(&format!("[server]\nresult_ttl_s = {ttl}\n")).path()).unwrap();
        let b = check_file(operator(&format!("[server]\nresult_ttl_s = {other}\n")).path()).unwrap();
        prop_assert_eq!(a.sha256 == b.sha256, ttl == other);
        prop_assert_eq!(sha256(&a.config), a.sha256.clone());
    }

    #[test]
    fn hash_is_stable_under_reordering(ttl in 1u64..86_400, drain in 1u64..600) {
        let one = format!("[server]\nresult_ttl_s = {ttl}\n[shutdown]\ndrain_s = {drain}\n");
        let two = format!("[shutdown]\ndrain_s = {drain}\n\n[server]\nresult_ttl_s = {ttl}\n");
        prop_assert_eq!(check_file(operator(&one).path()).unwrap().sha256, check_file(operator(&two).path()).unwrap().sha256);
    }

    #[test]
    fn arbitrary_text_never_panics_the_loader(text in ".{0,200}") {
        let _ = check_file(operator(&text).path());
    }

    #[test]
    fn arbitrary_env_never_panics_the_loader(name in "[A-Z_]{0,12}", value in ".{0,20}") {
        let key = format!("OT_ENGINE__{name}");
        let env = MapEnv::new([(key.as_str(), value.as_str())]);
        let _ = load(&LoadInputs { operator_file: None, env: &env, gpu: None });
    }

    // Concentrates on the characters figment's value parser treats specially.
    #[test]
    fn quoted_escaped_non_ascii_env_never_panics_the_loader(value in "[\"\\\\a-z\u{a1}\u{e9}\u{1f600}\\[\\],]{0,16}") {
        let env = MapEnv::new([("OT_ENGINE__DECODE__ALLOWED_HOSTS", value.as_str())]);
        let _ = load(&LoadInputs { operator_file: None, env: &env, gpu: None });
    }
}
