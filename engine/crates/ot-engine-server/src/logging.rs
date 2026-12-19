//! Logs and traces: `tracing` to stderr, JSON or text per `observability.log_format`, filtered
//! by `RUST_LOG` (default `info`), the v0.7.0 sidecar's logging policy.
//!
//! Traces are OFF unless `TRACING_ENABLED=true` (the one switch every service shares) AND an OTLP
//! endpoint is configured with the standard OpenTelemetry variables
//! (`OTEL_EXPORTER_OTLP_ENDPOINT` or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`); then spans
//! go out over HTTP protobuf through the SDK's batch processor (its own thread and a bounded
//! queue; the engine opens no listener and adds no channel). `OTEL_SDK_DISABLED=true` or
//! `OTEL_TRACES_EXPORTER=none` turns it off again; the exporter itself reads the rest of the
//! `OTEL_EXPORTER_OTLP_*` family, the sampler `OTEL_TRACES_SAMPLER*`, the resource
//! `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES`.
//!
//! `RUST_LOG` filters the log layer only (a per-layer filter), so `RUST_LOG=warn` drops no span
//! from the trace.
//!
//! Docs: <https://docs.rs/tracing-subscriber/0.3.23/tracing_subscriber/fmt/index.html>,
//! <https://docs.rs/tracing-subscriber/0.3.23/tracing_subscriber/layer/index.html#per-layer-filtering>,
//! <https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/>,
//! <https://docs.rs/opentelemetry-otlp/0.33.1/opentelemetry_otlp/>.

use opentelemetry::trace::TracerProvider as _;
use opentelemetry_otlp::{Protocol, SpanExporter, WithExportConfig};
use opentelemetry_sdk::Resource;
use opentelemetry_sdk::trace::SdkTracerProvider;
use ot_engine_config::LogFormat;
use tracing_subscriber::filter::LevelFilter;
use tracing_subscriber::layer::SubscriberExt;
use tracing_subscriber::util::SubscriberInitExt;
use tracing_subscriber::{EnvFilter, Layer, Registry};

/// The service name when `OTEL_SERVICE_NAME` is unset.
const DEFAULT_SERVICE_NAME: &str = "ot-engine";

/// Flushes and stops the span exporter when dropped; hold it for the life of the process.
#[derive(Debug)]
#[must_use = "dropping the guard stops the span exporter"]
pub(crate) struct TraceGuard(Option<SdkTracerProvider>);

impl Drop for TraceGuard {
    fn drop(&mut self) {
        if let Some(Err(e)) = self.0.take().map(|p| p.shutdown()) {
            tracing::warn!(error = %e, "the trace exporter did not shut down cleanly");
        }
    }
}

fn var(name: &str) -> Option<String> {
    std::env::var(name).ok().filter(|v| !v.is_empty())
}

/// Whether the environment asks for span export.
fn traces_enabled() -> bool {
    traces_enabled_in(&var)
}

/// [`traces_enabled`] over any variable lookup, so a test needs no process environment.
fn traces_enabled_in(get: &dyn Fn(&str) -> Option<String>) -> bool {
    if get("OTEL_SDK_DISABLED").is_some_and(|v| v.eq_ignore_ascii_case("true")) {
        return false;
    }
    if get("OTEL_TRACES_EXPORTER").is_some_and(|v| v.eq_ignore_ascii_case("none")) {
        return false;
    }
    if !get("TRACING_ENABLED").is_some_and(|v| v.eq_ignore_ascii_case("true")) {
        return false;
    }
    get("OTEL_EXPORTER_OTLP_ENDPOINT").is_some()
        || get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT").is_some()
}

/// The tracer provider the environment describes: OTLP over HTTP protobuf, batched.
fn provider() -> Result<SdkTracerProvider, opentelemetry_otlp::ExporterBuildError> {
    let exporter = SpanExporter::builder()
        .with_http()
        .with_protocol(Protocol::HttpBinary)
        .build()?;
    let mut resource = Resource::builder();
    if var("OTEL_SERVICE_NAME").is_none() {
        resource = resource.with_service_name(DEFAULT_SERVICE_NAME);
    }
    Ok(SdkTracerProvider::builder()
        .with_resource(resource.build())
        .with_batch_exporter(exporter)
        .build())
}

/// Installs the global subscriber. A second call (tests) leaves the first in place. Hold the
/// returned guard for the life of the process: dropping it flushes and stops the span exporter.
#[must_use = "dropping the guard stops the span exporter"]
pub fn init(format: LogFormat) -> impl std::fmt::Debug {
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info"));
    let fmt = tracing_subscriber::fmt::layer().with_writer(std::io::stderr);
    let fmt = match format {
        LogFormat::Json => fmt.json().with_filter(filter).boxed(),
        LogFormat::Text => fmt.with_filter(filter).boxed(),
    };
    let (provider, failure) = if traces_enabled() {
        match provider() {
            Ok(p) => (Some(p), None),
            Err(e) => (None, Some(e)),
        }
    } else {
        (None, None)
    };
    // INFO and above: the engine's own spans, not the TRACE spans of hyper and h2.
    let otel = provider.as_ref().map(|p| {
        tracing_opentelemetry::layer()
            .with_tracer(p.tracer(DEFAULT_SERVICE_NAME))
            .with_filter(LevelFilter::INFO)
    });
    let installed = Registry::default().with(fmt).with(otel).try_init().is_ok();
    if let Some(e) = failure {
        tracing::warn!(error = %e, "the trace exporter could not start: tracing is off");
    } else if installed && provider.is_some() {
        tracing::info!("trace export is on (OTLP over HTTP protobuf)");
    }
    TraceGuard(if installed { provider } else { None })
}

#[cfg(test)]
mod tests {
    use super::traces_enabled_in;

    fn env(pairs: &'static [(&'static str, &'static str)]) -> impl Fn(&str) -> Option<String> {
        move |k| {
            pairs
                .iter()
                .find(|(n, _)| *n == k)
                .map(|(_, v)| (*v).to_string())
        }
    }

    const ENDPOINT: (&str, &str) = ("OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel-collector:4318");

    #[test]
    fn an_endpoint_without_the_switch_builds_no_exporter() {
        assert!(!traces_enabled_in(&env(&[ENDPOINT])));
        assert!(!traces_enabled_in(&env(&[
            ENDPOINT,
            ("TRACING_ENABLED", "false")
        ])));
        assert!(!traces_enabled_in(&env(&[
            ENDPOINT,
            ("TRACING_ENABLED", "")
        ])));
    }

    #[test]
    fn the_switch_without_an_endpoint_builds_no_exporter() {
        assert!(!traces_enabled_in(&env(&[("TRACING_ENABLED", "true")])));
    }

    #[test]
    fn the_switch_and_an_endpoint_build_the_exporter() {
        assert!(traces_enabled_in(&env(&[
            ENDPOINT,
            ("TRACING_ENABLED", "true")
        ])));
        assert!(traces_enabled_in(&env(&[
            ENDPOINT,
            ("TRACING_ENABLED", "TRUE")
        ])));
    }

    #[test]
    fn the_standard_off_switches_still_win() {
        assert!(!traces_enabled_in(&env(&[
            ENDPOINT,
            ("TRACING_ENABLED", "true"),
            ("OTEL_SDK_DISABLED", "true"),
        ])));
    }
}
