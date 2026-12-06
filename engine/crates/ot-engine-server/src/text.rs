//! The `Text` service in the engine server: the served roles, the gRPC service and the
//! OpenAI-compatible embeddings route, over [`ot_engine_text::TextService`].
//!
//! Both deployment shapes come from `text.roles` (full-pipeline plan section 10.1): `["all"]`
//! serves every capability this build has a backend for in this one process; a list of role
//! names serves only those, so the same binary runs as an embedder (or reranker, or PII)
//! service scaled on its own. The served roles are the advertised `text.*` features, so a
//! client routes each call to an engine whose `Admin.Capacity` lists it.

use std::sync::Arc;

use ot_engine_text::{Backends, LaneConfig, RoleSelection, TextService};

use crate::routes::{Components, RouteCtx, RouteError};

/// The lane sizing of `[text]` and `admission.backfill_min_share`.
fn lane_config(ctx: &RouteCtx<'_>) -> LaneConfig {
    let c = &ctx.settings.config;
    LaneConfig {
        queue_size: usize::try_from(c.text.queue_size).unwrap_or(usize::MAX),
        workers: usize::try_from(c.text.workers).unwrap_or(usize::MAX),
        backfill_min_share: c.admission.backfill_min_share,
    }
}

/// Starts the `Text` service over `backends` with the configured roles and adds its gRPC
/// service, its HTTP routes, its features and its models to `components`. A role named in
/// `text.roles` without a backend leaves the engine not ready, naming the role.
///
/// # Errors
///
/// The signature is the registration's; a missing role is reported through readiness.
pub fn install(
    ctx: &RouteCtx<'_>,
    components: &mut Components,
    backends: Backends,
) -> Result<(), RouteError> {
    let selection = RoleSelection::from_config(&ctx.settings.config.text.roles);
    let service = match TextService::start(
        backends,
        &selection,
        lane_config(ctx),
        ctx.readiness.clone(),
    ) {
        Ok(s) => Arc::new(s),
        Err(missing) => {
            tracing::error!(%missing, "the text roles cannot be served");
            components.not_ready = Some(match components.not_ready.take() {
                Some(earlier) => format!("{earlier}; {missing}"),
                None => missing.to_string(),
            });
            return Ok(());
        }
    };
    if service.roles().is_empty() {
        return Ok(());
    }
    tracing::info!(roles = ?service.features(), "serving text roles");
    components.features.extend(service.features());
    components.loaded_models.extend(service.loaded_models());
    components.grpc = std::mem::take(&mut components.grpc).add_service(crate::grpc::text::service(
        Arc::clone(&service),
        ctx.settings.max_message_bytes,
    ));
    components.http =
        std::mem::take(&mut components.http).merge(crate::http::openai::router(service));
    Ok(())
}

/// The registration `routes::register` calls. The native backends arrive with RF-T2; until
/// then a build has none, so `["all"]` serves no `Text` role and a named role leaves the engine
/// not ready.
///
/// # Errors
///
/// As [`install`].
pub fn register(ctx: &RouteCtx<'_>, components: &mut Components) -> Result<(), RouteError> {
    install(ctx, components, Backends::default())
}
