//! Registers on-demand HLS playback (docs/design/v080_media_playback_plan.md section 3): a
//! playback-only media child runner (its own `playback.max_sessions` slots, so a viewer never
//! takes a decode slot from a transcription), the service over the `[playback]` cache, its
//! sweeper, and the routes behind the internal secret. On a host whose card an earlier
//! registration opened, sessions lease NVDEC/NVENC capacity from that card's VRAM governor
//! ([`crate::playback_gpu::GpuGate`]); without one, playback runs on the CPU.

use std::sync::Arc;

use ot_engine_audio::child::OsSupervisor;
use ot_engine_audio::ffmpeg::runner::Runner;
use ot_engine_playback::child::ChildBackend;
use ot_engine_playback::service::Playback;

use crate::http::playback::{router, settings};
use crate::playback_gpu::GpuGate;
use crate::playback_metrics::PlaybackSink;
use crate::routes::{Components, RouteCtx, RouteError};

/// Builds the service and adds its routes and sweeper. Playback is an extra: when its runner or
/// cache cannot be set up the engine serves everything else, logs why at ERROR, and the backend
/// sees no playback routes (`/stream-url` then answers `playback: unavailable`).
pub fn register(ctx: &RouteCtx<'_>, components: &mut Components) {
    match build(ctx, components.card.as_ref()) {
        Ok(routes) => {
            components.http = std::mem::take(&mut components.http).merge(routes);
            components.features.push("playback.v1");
        }
        Err(e) => tracing::error!(error = %e, "on-demand playback is not served"),
    }
}

fn build(
    ctx: &RouteCtx<'_>,
    card: Option<&crate::gpu_glue::CardLedger>,
) -> Result<axum::Router, RouteError> {
    let cfg = &ctx.settings.config;
    let settings = settings(&cfg.playback);
    let mut runner = crate::decode_settings::runner_settings(cfg)?;
    // Copies and outputs of the playback runner live in the playback cache, never in the
    // decode spool; it holds one slot per job plus one for a probe.
    let scratch = settings.cache_dir.join(".runner");
    runner.input_spool_dir = scratch.join("input");
    runner.output_dir = scratch.join("output");
    runner.input_spool_max_bytes = settings.source_max_bytes;
    runner.max_concurrent = settings.max_sessions.saturating_add(1);
    let decode_metrics: Arc<dyn ot_engine_audio::metrics::DecodeMetrics> =
        Arc::clone(ctx.metrics) as _;
    let runner = Arc::new(Runner::with(runner, Arc::new(OsSupervisor), decode_metrics));
    let mut backend = ChildBackend::new(
        runner,
        Arc::new(crate::decode_settings::ssrf_policy(&cfg.decode)),
        crate::ingest::audio::HTTP,
    );
    const MIB: u64 = 1 << 20;
    match card {
        Some(card) => {
            backend = backend.with_gpu(Arc::new(GpuGate::new(
                Arc::clone(&card.governor),
                cfg.playback.nvenc_max_sessions,
                cfg.playback.nvenc_session_mib.saturating_mul(MIB),
                cfg.playback.nvdec_session_mib.saturating_mul(MIB),
            )));
        }
        None => tracing::info!("playback: no card is open, every session runs on the CPU"),
    }
    let metrics = Arc::new(PlaybackSink(Arc::clone(ctx.metrics)));
    let playback = Arc::new(Playback::new(settings, Arc::new(backend))?.with_metrics(metrics));
    // The sweeper lives as long as the runtime; a stopping engine drops it with the runtime.
    tokio::spawn(Arc::clone(&playback).run_sweeper(std::future::pending()));
    Ok(router(playback, ctx.secret.clone()))
}
