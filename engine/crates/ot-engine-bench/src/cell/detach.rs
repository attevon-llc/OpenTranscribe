//! The engine file of a run whose live tokens are minted here.
//!
//! The application's `LiveControl` endpoint knows no session this harness minted: it answers
//! `live token rejected`, and the engine then revokes the session. With `--mint local` the engine
//! is therefore started with a `live.control_url` nothing answers on, where a control call fails
//! and the session goes on (the engine's own rule for an unreachable control endpoint).

use std::path::Path;

use ot_engine_config::{EngineConfig, canonical};

/// A loopback address with no listener (the TCP discard port, which a host does not serve).
pub(crate) const UNREACHABLE_CONTROL_URL: &str = "http://127.0.0.1:9";

/// `config` with its control endpoint made unreachable and nothing else changed.
#[must_use]
pub(crate) fn detach_control(config: &EngineConfig) -> EngineConfig {
    let mut detached = config.clone();
    detached.live.control_url = UNREACHABLE_CONTROL_URL.to_owned();
    detached
}

/// Writes [`detach_control`] of `config` to `path`, as an operator file.
///
/// # Errors
///
/// The I/O error of writing `path`.
pub(crate) fn write_detached(config: &EngineConfig, path: &Path) -> std::io::Result<()> {
    std::fs::write(path, canonical(&detach_control(config)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tune::testing::base_config;

    #[test]
    fn only_the_control_url_changes() {
        let config = base_config();
        let detached = detach_control(&config);
        assert_eq!(detached.live.control_url, UNREACHABLE_CONTROL_URL);
        let mut restored = detached;
        restored
            .live
            .control_url
            .clone_from(&config.live.control_url);
        assert_eq!(restored, config);
    }

    #[test]
    fn the_written_file_loads_back_as_the_detached_config() {
        use ot_engine_config::{LoadInputs, MapEnv, load};
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("engine.toml");
        let config = base_config();
        write_detached(&config, &path).unwrap();
        let loaded = load(&LoadInputs {
            operator_file: Some(&path),
            env: &MapEnv::new([("OT_ENGINE__GPU__PROFILE", "rtx3080ti-12g")]),
            gpu: None,
        })
        .unwrap();
        assert_eq!(loaded.config, detach_control(&config));
    }
}
