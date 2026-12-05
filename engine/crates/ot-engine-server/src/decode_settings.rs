//! The decoder child's and the URL fence's settings, built from `[decode]` in one place.
//!
//! Whatever builds a [`ChildDecoder`](ot_engine_audio::session::ChildDecoder) or an
//! [`SsrfPolicy`] takes them from here, so two production rules cannot be skipped by a second
//! construction site:
//!
//! - `require_sandbox` is always `true`. [`ChildSettings`] has no default for it on purpose, and
//!   there is no configuration key for it: a deployment cannot turn the sandbox check off, only
//!   a test with a child that does not sandbox itself builds its own settings.
//! - `allow_private_networks` comes from `decode.allow_private_networks`, which is `false` in
//!   `defaults.toml`. A compose deployment whose MinIO lives on the compose network sets it
//!   (docker-compose.engine.yml), and says why there.

use std::time::Duration;

use ot_engine_audio::session::ChildSettings;
use ot_engine_audio::ssrf::SsrfPolicy;
use ot_engine_config::DecodeConfig;

/// Wait before SIGTERM and after it when ending a decoder child.
pub const REAP_GRACE: Duration = Duration::from_secs(5);

const MIB: u64 = 1024 * 1024;

/// A `[decode]` value the decoder cannot use.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum DecodeSettingsError {
    /// `decode.concurrency` still waits for its measurement row.
    #[error("decode.concurrency is still pending the measurement row {0}")]
    Pending(String),
    /// A size does not fit this platform.
    #[error("{key} = {value} MiB does not fit in memory on this platform")]
    Size {
        /// The config key.
        key: &'static str,
        /// Its value.
        value: u64,
    },
}

fn bytes(key: &'static str, mib: u64) -> Result<usize, DecodeSettingsError> {
    mib.checked_mul(MIB)
        .and_then(|b| usize::try_from(b).ok())
        .ok_or(DecodeSettingsError::Size { key, value: mib })
}

/// The decoder child's settings. `require_sandbox` is `true`, whatever the configuration says.
///
/// # Errors
///
/// [`DecodeSettingsError`] when `decode.concurrency` is pending or a size does not fit.
pub fn child_settings(decode: &DecodeConfig) -> Result<ChildSettings, DecodeSettingsError> {
    let concurrency = match &decode.concurrency {
        ot_engine_config::Resolvable::Value(v) => *v,
        ot_engine_config::Resolvable::Pending(row) => {
            return Err(DecodeSettingsError::Pending(row.clone()));
        }
    };
    Ok(ChildSettings {
        read_ahead_bytes: bytes("decode.read_ahead_mib", decode.read_ahead_mib)?,
        read_chunk_bytes: bytes("decode.read_chunk_mib", decode.read_chunk_mib)?,
        reap_grace: REAP_GRACE,
        first_audio_timeout: Duration::from_secs(decode.first_audio_timeout_s),
        max_concurrent: usize::try_from(concurrency).unwrap_or(usize::MAX),
        require_sandbox: true,
    })
}

/// The fence for presigned URLs: `decode.allowed_hosts`, and private networks only when
/// `decode.allow_private_networks` says so.
#[must_use]
pub fn ssrf_policy(decode: &DecodeConfig) -> SsrfPolicy {
    SsrfPolicy::new(
        decode.allowed_hosts.iter().cloned(),
        decode.allow_private_networks,
    )
}

#[cfg(test)]
mod tests {
    use std::net::{IpAddr, Ipv4Addr};

    use ot_engine_config::{EngineConfig, LoadInputs, MapEnv, load};

    use super::*;

    fn decode(env: &[(&str, &str)]) -> DecodeConfig {
        let mut vars = vec![("OT_ENGINE__DECODE__CONCURRENCY", "4")];
        vars.extend_from_slice(env);
        let map = MapEnv(
            vars.into_iter()
                .map(|(k, v)| (k.to_owned(), v.to_owned()))
                .collect(),
        );
        let loaded = load(&LoadInputs {
            operator_file: None,
            env: &map,
            gpu: None,
        })
        .unwrap();
        let config: EngineConfig = loaded.config;
        config.decode
    }

    #[test]
    fn the_sandbox_check_is_always_on() {
        let settings = child_settings(&decode(&[])).unwrap();
        assert!(settings.require_sandbox);
        assert_eq!(settings.max_concurrent, 4);
        assert_eq!(settings.read_chunk_bytes, 4 << 20);
    }

    #[test]
    fn a_pending_concurrency_is_named_not_guessed() {
        let mut cfg = decode(&[]);
        cfg.concurrency = ot_engine_config::Resolvable::pending("S8");
        assert_eq!(
            child_settings(&cfg).unwrap_err(),
            DecodeSettingsError::Pending("S8".into())
        );
    }

    #[test]
    fn private_networks_follow_the_configuration_and_link_local_never_does() {
        let private = IpAddr::V4(Ipv4Addr::new(10, 0, 0, 7));
        let metadata = IpAddr::V4(Ipv4Addr::new(169, 254, 169, 254));
        let closed = ssrf_policy(&decode(&[]));
        assert!(closed.check_addr(private).is_err());
        let open = ssrf_policy(&decode(&[(
            "OT_ENGINE__DECODE__ALLOW_PRIVATE_NETWORKS",
            "true",
        )]));
        assert!(open.check_addr(private).is_ok());
        assert!(open.check_addr(metadata).is_err());
    }
}
