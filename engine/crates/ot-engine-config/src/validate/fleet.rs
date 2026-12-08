//! `[fleet]` rules, beside the rest of `validate.rs`.

use super::Checker;
use crate::schema::EngineConfig;

/// `[fleet]`: a record needs a reachable URL and the Redis it is written to.
pub(super) fn fleet(k: &mut Checker<'_>, c: &EngineConfig) {
    let f = &c.fleet;
    k.range("fleet.heartbeat_ttl_s", f.heartbeat_ttl_s, 3, 300);
    let named = |ch: char| ch.is_ascii_lowercase() || ch.is_ascii_digit() || ch == '-';
    if !f.family.chars().all(named) {
        k.fail("fleet.family", &f.family, "only a-z, 0-9 and -");
    }
    if !f.advertised() {
        return;
    }
    let host = f
        .advertise_url
        .strip_prefix("http://")
        .or_else(|| f.advertise_url.strip_prefix("https://"))
        .and_then(|rest| rest.split(['/', ':']).next())
        .unwrap_or_default();
    if host.is_empty() {
        k.fail(
            "fleet.advertise_url",
            &f.advertise_url,
            "must be http://<host>[:<port>] or https://<host>[:<port>]",
        );
    }
    if c.live.redis_url.is_empty() {
        k.fail(
            "live.redis_url",
            &c.live.redis_url,
            "must be set while fleet.advertise_url is (the registry is in that Redis)",
        );
    }
}
