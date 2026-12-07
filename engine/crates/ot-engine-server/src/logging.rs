//! Logs: `tracing` to stderr, JSON or text per `observability.log_format`, filtered by
//! `RUST_LOG` (default `info`), the v0.7.0 sidecar's logging policy [MP §3.9].
//!
//! Docs: <https://docs.rs/tracing-subscriber/0.3.23/tracing_subscriber/fmt/index.html>.

use ot_engine_config::LogFormat;
use tracing_subscriber::EnvFilter;

/// Installs the global subscriber. A second call (tests) leaves the first in place.
pub fn init(format: LogFormat) {
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info"));
    let builder = tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_writer(std::io::stderr);
    let _ = match format {
        LogFormat::Json => builder.json().try_init(),
        LogFormat::Text => builder.try_init(),
    };
}
