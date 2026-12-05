//! Canonical serialisation of the effective configuration and its sha256.

use sha2::{Digest, Sha256};

use crate::schema::EngineConfig;

/// The configuration as canonical TOML: tables are sorted maps, so key order in any source file
/// cannot change the text. Pending values serialise as `{ pending = "<row>" }`, so they count.
#[must_use]
pub fn canonical(config: &EngineConfig) -> String {
    // The schema is plain data, so conversion to a TOML value cannot fail; an empty string on
    // that impossible path would hash differently from every real config.
    toml::Value::try_from(config)
        .and_then(|v| toml::to_string(&v))
        .unwrap_or_default()
}

/// Lower-case hex sha256 of [`canonical`].
#[must_use]
pub fn sha256(config: &EngineConfig) -> String {
    Sha256::digest(canonical(config).as_bytes()).iter().fold(
        String::with_capacity(64),
        |mut out, b| {
            out.push_str(&format!("{b:02x}"));
            out
        },
    )
}
