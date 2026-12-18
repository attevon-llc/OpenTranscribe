//! The media child's and the URL fence's settings, built from `[decode]` and `[scratch]` in one
//! place.
//!
//! Whatever builds a [`Runner`](ot_engine_audio::ffmpeg::runner::Runner) or an [`SsrfPolicy`]
//! takes them from here:
//!
//! - the child is always sandboxed: `child::spawn` has no unsandboxed form and the runner checks
//!   `/proc/<pid>/status` before it hands over a byte, so there is nothing to configure;
//! - ffmpeg comes from `decode.ffmpeg_path`, never a `PATH` lookup;
//! - `allow_private_networks` comes from `decode.allow_private_networks`, which is `false` in
//!   `defaults.toml`. A compose deployment whose MinIO lives on the compose network sets it
//!   (docker-compose.engine.yml), and says why there.

use std::time::Duration;

use std::path::PathBuf;

use ot_engine_audio::ffmpeg::runner::RunnerSettings;
use ot_engine_audio::ssrf::SsrfPolicy;
use ot_engine_config::{DecodeConfig, EngineConfig};

/// Wait before SIGTERM, after it, and after SIGKILL when ending a media child.
pub(crate) const REAP_GRACE: Duration = Duration::from_secs(5);

const MIB: u64 = 1024 * 1024;

/// A `[decode]` value the decoder cannot use.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub(crate) enum DecodeSettingsError {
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

/// The media child's settings: `[decode]`, with the input copies and file outputs under
/// `scratch.spool_dir`.
///
/// # Errors
///
/// [`DecodeSettingsError`] when `decode.concurrency` is pending or a size does not fit.
pub(crate) fn runner_settings(cfg: &EngineConfig) -> Result<RunnerSettings, DecodeSettingsError> {
    let decode = &cfg.decode;
    let concurrency = match &decode.concurrency {
        ot_engine_config::Resolvable::Value(v) => *v,
        ot_engine_config::Resolvable::Pending(row) => {
            return Err(DecodeSettingsError::Pending(row.clone()));
        }
    };
    let spool = PathBuf::from(&cfg.scratch.spool_dir);
    let chunk = bytes("decode.read_chunk_mib", decode.read_chunk_mib)?;
    Ok(RunnerSettings {
        ffmpeg: PathBuf::from(&decode.ffmpeg_path),
        input_spool_dir: spool.join("input"),
        input_spool_max_bytes: decode.input_spool_max_mib.checked_mul(MIB).ok_or(
            DecodeSettingsError::Size {
                key: "decode.input_spool_max_mib",
                value: decode.input_spool_max_mib,
            },
        )?,
        output_dir: spool.join("output"),
        read_chunk_bytes: u32::try_from(chunk).map_err(|_| DecodeSettingsError::Size {
            key: "decode.read_chunk_mib",
            value: decode.read_chunk_mib,
        })?,
        reap_grace: REAP_GRACE,
        max_concurrent: usize::try_from(concurrency).unwrap_or(usize::MAX),
    })
}

/// The fence for presigned URLs: `decode.allowed_hosts`, and private networks only when
/// `decode.allow_private_networks` says so.
#[must_use]
pub(crate) fn ssrf_policy(decode: &DecodeConfig) -> SsrfPolicy {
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

    fn config(env: &[(&str, &str)]) -> EngineConfig {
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
        loaded.config
    }

    fn decode(env: &[(&str, &str)]) -> DecodeConfig {
        config(env).decode
    }

    #[test]
    fn ffmpeg_comes_from_the_configured_path_and_scratch_holds_the_copies() {
        let settings = runner_settings(&config(&[])).unwrap();
        assert_eq!(settings.ffmpeg, PathBuf::from("/opt/ffmpeg/bin/ffmpeg"));
        assert_eq!(settings.max_concurrent, 4);
        assert_eq!(settings.read_chunk_bytes, 4 << 20);
        assert!(
            settings
                .input_spool_dir
                .starts_with("/var/lib/ot-engine/spool")
        );
        assert_eq!(settings.input_spool_max_bytes, 16384 * MIB);
    }

    #[test]
    fn a_pending_concurrency_is_named_not_guessed() {
        let mut cfg = config(&[]);
        cfg.decode.concurrency = ot_engine_config::Resolvable::pending("S8");
        assert_eq!(
            runner_settings(&cfg).unwrap_err(),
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
