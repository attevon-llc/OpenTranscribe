//! The trace context of a request: the W3C `traceparent` header in gRPC metadata becomes the
//! parent of the job's span, so the stage spans the core opens under it join the caller's trace.
//!
//! Nothing here exports anything (that is `logging`, and only when `TRACING_ENABLED=true`
//! and `OTEL_EXPORTER_OTLP_*` is set). With no OpenTelemetry layer installed `set_parent` does nothing, and a request without
//! a `traceparent` is never looked at beyond one metadata lookup.
//!
//! Docs: <https://docs.rs/opentelemetry_sdk/0.33.1/opentelemetry_sdk/propagation/struct.TraceContextPropagator.html>,
//! <https://docs.rs/tracing-opentelemetry/0.34.0/tracing_opentelemetry/trait.OpenTelemetrySpanExt.html#tymethod.set_parent>,
//! <https://www.w3.org/TR/trace-context/>.

use opentelemetry::propagation::{Extractor, TextMapPropagator};
use opentelemetry_sdk::propagation::TraceContextPropagator;
use tonic::metadata::{KeyRef, MetadataMap};
use tracing_opentelemetry::OpenTelemetrySpanExt;

/// The metadata header that carries the context.
const TRACEPARENT: &str = "traceparent";

/// Reads propagation fields out of a request's gRPC metadata.
struct MetadataExtractor<'a>(&'a MetadataMap);

impl Extractor for MetadataExtractor<'_> {
    fn get(&self, key: &str) -> Option<&str> {
        self.0.get(key).and_then(|v| v.to_str().ok())
    }

    fn keys(&self) -> Vec<&str> {
        self.0
            .keys()
            .map(|k| match k {
                KeyRef::Ascii(k) => k.as_str(),
                KeyRef::Binary(k) => k.as_str(),
            })
            .collect()
    }
}

/// The span of one job: a child of the caller's trace when `metadata` carries a `traceparent`
/// (and an OpenTelemetry layer is installed), a root span otherwise. Only the job id and the
/// class are attributes: no file name, transcript text or user id.
///
/// The job registry takes the span that is current when a job is admitted (`JobCtx::span`), so
/// call this and run `submit` inside it.
#[must_use]
pub(crate) fn job_span(
    metadata: &MetadataMap,
    job_id: impl std::fmt::Display,
    class: impl std::fmt::Display,
) -> tracing::Span {
    let span = tracing::info_span!("job", job_id = %job_id, class = %class);
    if metadata.contains_key(TRACEPARENT) {
        let parent = TraceContextPropagator::new().extract(&MetadataExtractor(metadata));
        // The only failure is "no OpenTelemetry layer installed": tracing is off, as intended.
        let _ = span.set_parent(parent);
    }
    span
}
