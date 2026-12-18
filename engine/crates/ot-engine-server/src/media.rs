//! The `MediaService` registration: the shared media child, its startup check against the
//! pinned ffmpeg, and the service itself (`grpc::media`), added once the recogniser's
//! registration has loaded the alignment models `Align` shares.
//!
//! One [`AudioIngest`] per process serves decoding (diarization, `Embed` with a source, jobs) and
//! the `MediaService` RPCs, so they share one runner and its `decode.concurrency` slots. A wrong ffmpeg
//! (another version, a missing encoder or muxer) trips the engine's fault latch at startup:
//! `/readyz` answers 503 with the reason, and every media request is refused with it.

use std::sync::Arc;

use ot_engine_audio::ffmpeg::verify::PINNED_VERSION;

use crate::ingest::audio::AudioIngest;
use crate::routes::{Components, RouteCtx, RouteError};

/// The features the `MediaService` always serves (`media.align` only with an alignment model:
/// [`ALIGN_FEATURE`]).
pub(crate) const FEATURES: [&str; 10] = [
    "media.audio_export",
    "media.audio_export.flac",
    "media.probe",
    "media.redact",
    "media.rendition",
    "media.stitch",
    "media.subtitle_mux",
    "media.thumbnail",
    "media.waveform",
    "media.wav",
];

/// Served when an alignment model is loaded.
pub(crate) const ALIGN_FEATURE: &str = "media.align";

/// Builds the shared media child. A spool directory or a `[decode]` value the child cannot use
/// leaves the engine serving but not ready, with the reason.
///
/// # Errors
///
/// None today; the signature is the registrations'.
pub fn register(ctx: &RouteCtx<'_>, components: &mut Components) -> Result<(), RouteError> {
    let ingest = match AudioIngest::from_config(&ctx.settings.config, Arc::clone(ctx.metrics)) {
        Ok(ingest) => Arc::new(ingest),
        Err(reason) => {
            tracing::error!(%reason, "the media child cannot be set up");
            components
                .not_ready
                .get_or_insert(format!("media child: {reason}"));
            return Ok(());
        }
    };
    let check = Arc::clone(&ingest);
    let latch = ctx.readiness.fault_latch();
    tokio::spawn(async move {
        match check.ensure_verified().await {
            Ok(verified) => {
                tracing::info!(version = %verified.version, "ffmpeg is the pinned build")
            }
            Err(e) => {
                tracing::error!(error = %e, "ffmpeg is not the pinned build");
                latch.trip(e.to_string());
            }
        }
    });
    components.health.insert(
        "ffmpeg_pinned_version".into(),
        serde_json::Value::from(PINNED_VERSION),
    );
    components.features.extend(FEATURES);
    components.media = Some(ingest);
    Ok(())
}

/// Registers the `MediaService` over the shared media child, with the alignment models the
/// recogniser's registration loaded (none: `Align` is not advertised). A no-op when the child
/// could not be set up.
///
/// # Errors
///
/// None today; the signature is the registrations'.
pub fn register_service(ctx: &RouteCtx<'_>, components: &mut Components) -> Result<(), RouteError> {
    let Some(ingest) = components.media.clone() else {
        return Ok(());
    };
    let alignment = components
        .jobs
        .asr
        .as_ref()
        .map(|asr| Arc::clone(&asr.align))
        .unwrap_or_default();
    if !alignment.is_empty() {
        components.features.push(ALIGN_FEATURE);
    }
    components.grpc =
        std::mem::take(&mut components.grpc).add_service(crate::grpc::media::service(
            crate::grpc::media::Parts {
                ingest,
                alignment,
                admission: ctx.admission.clone(),
                readiness: ctx.readiness.clone(),
            },
            ctx.settings.max_message_bytes,
            ctx.settings.result_chunk_bytes,
        ));
    Ok(())
}
