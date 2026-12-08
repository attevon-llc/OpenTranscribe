//! `[mirror]` rules, beside the rest of `validate.rs`.

use super::Checker;
use crate::schema::EngineConfig;

/// `[mirror]`: a configured mirror needs its bucket, its credentials and a models root, and its
/// prefixes are relative keys.
pub(super) fn mirror(k: &mut Checker<'_>, c: &EngineConfig) {
    let m = &c.mirror;
    if !m.enabled() {
        return;
    }
    k.range("mirror.request_timeout_s", m.request_timeout_s, 1, 3600);
    k.range("mirror.max_retries", u64::from(m.max_retries), 0, 10);
    for (key, value) in [
        ("mirror.bucket", &m.bucket),
        ("mirror.access_key_file", &m.access_key_file),
        ("mirror.secret_key_file", &m.secret_key_file),
        ("mirror.models_root", &m.models_root),
    ] {
        if value.is_empty() {
            k.fail(key, value, "must be set while mirror.endpoint is");
        }
    }
    for (key, value) in [
        ("mirror.models_prefix", &m.models_prefix),
        ("mirror.kernel_cache_prefix", &m.kernel_cache_prefix),
    ] {
        let relative = !value.starts_with('/')
            && !value.ends_with('/')
            && value
                .split('/')
                .all(|part| !part.is_empty() && part != "..");
        if !value.is_empty() && !relative {
            k.fail(
                key,
                value,
                "a relative key prefix such as `models`, no `..`",
            );
        }
    }
    if m.models_prefix.is_empty() && m.kernel_cache_prefix.is_empty() {
        k.fail(
            "mirror.models_prefix",
            &m.models_prefix,
            "the mirror syncs nothing: set it or mirror.kernel_cache_prefix",
        );
    }
}
