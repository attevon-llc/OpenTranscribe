//! The `Text` service in the engine server: the served roles, the gRPC service and the
//! OpenAI-compatible embeddings route, over [`ot_engine_text::TextService`].
//!
//! Both deployment shapes come from `text.roles` (full-pipeline plan section 10.1): `["all"]`
//! serves every capability this build has a backend for in this one process; a list of role
//! names serves only those, so the same binary runs as an embedder (or reranker, or PII)
//! service scaled on its own. The served roles are the advertised `text.*` features, so a
//! client routes each call to an engine whose `AdminService.Capacity` lists it.

use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_config::{TextConfig, TextDevice};
use ot_engine_core::metrics::RoleLabel;
use ot_engine_core::{Admission, Class};
use ot_engine_gpu::{
    EvictingGovernor, GpuError, ModelRegistry, RegistrySettings, SystemClock, VramBudget, VramProbe,
};
use ot_engine_text::native::{
    CpuPlacement, CudaPlacement, EncoderPool, EncoderSpec, NativeSets, Placement, PoolSettings,
    build,
};
use ot_engine_text::{
    AudioBacklog, Backends, LaneConfig, ModelInfo, Role, RoleSelection, TextService,
};

use crate::cpu::CpuBudget;
use crate::gpu_glue::CardLedger;
use crate::models::manifest::Manifest;
use crate::models::provision::{self, State};
use crate::role_health::RoleSet;
use crate::routes::{Components, RouteCtx, RouteError};

/// Audio work in flight is any audio-second admission still holds for a running job (not
/// only for an uninterruptible unit of a job that has ended).
#[derive(Debug, Clone)]
pub struct AdmittedAudio(pub Admission);

impl AudioBacklog for AdmittedAudio {
    fn audio_busy(&self) -> bool {
        let s = self.0.snapshot();
        s.inflight_audio_s - s.deferred_audio_s > 0.0
    }
}

/// The lane sizing of `[text]` and `admission.backfill_min_share`.
fn lane_config(ctx: &RouteCtx<'_>) -> LaneConfig {
    let c = &ctx.settings.config;
    LaneConfig {
        queue_size: usize::try_from(c.text.queue_size).unwrap_or(usize::MAX),
        workers: usize::try_from(c.text.workers).unwrap_or(usize::MAX),
        backfill_min_share: c.admission.backfill_min_share,
        backfill_max_running: ctx.settings.cpu.backfill_max_running,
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
    let service = match TextService::start_with(
        backends,
        &selection,
        lane_config(ctx),
        ctx.readiness.clone(),
        Arc::new(AdmittedAudio(ctx.admission.clone())),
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
    components.oip.extend(crate::oip::embed::models(&service));
    components
        .embedding_models
        .extend(service.embedders().iter().map(|e| e.model().id.clone()));
    components.grpc = std::mem::take(&mut components.grpc).add_service(crate::grpc::text::service(
        Arc::clone(&service),
        ctx.settings.max_message_bytes,
    ));
    components.http = std::mem::take(&mut components.http)
        .merge(crate::http::openai::embeddings::router(service));
    Ok(())
}

/// The registration `routes::register` calls: the native backends of the configured model
/// sets ([`native_backends`]), then [`install`]. A set that is not verified or does not load
/// is logged and left out; a role named in `text.roles` that is then left without a backend
/// makes the engine not ready, naming it.
///
/// # Errors
///
/// As [`install`].
pub fn register(ctx: &RouteCtx<'_>, components: &mut Components) -> Result<(), RouteError> {
    let backends = native_backends(ctx, &mut components.card, &mut components.roles);
    install(ctx, components, backends)
}

/// The class a role's model serves, which orders its eviction (full-pipeline plan section 6):
/// toxicity scans and GLiNER (post-transcript PII redaction) are backfill and go first; the
/// reranker and the search embedder serve a person waiting and go last.
const fn eviction_class(role: Role) -> Class {
    match role {
        Role::Rerank | Role::Embed => Class::Interactive,
        _ => Class::Backfill,
    }
}

/// The verified set directory of `name`, or why it cannot be served.
fn verified_set(
    manifest: &Manifest,
    root: &Path,
    name: &str,
) -> Result<(std::path::PathBuf, ModelInfo, String), String> {
    let set = manifest.set(name).map_err(|e| e.to_string())?;
    let dir = set.path_under(root);
    let status = provision::serve_status(name, "text.models_dir", &dir);
    if status.state != State::Verified {
        return Err(format!(
            "model set `{name}` is {}: {}",
            status.state.as_str(),
            status.reason
        ));
    }
    let info = ModelInfo {
        id: set.repository.clone(),
        revision: set.revision.clone(),
    };
    Ok((dir, info, set.license.clone()))
}

/// What `[text]` asks for, from the sets that are verified under `text.models_dir`.
fn sets(t: &TextConfig, cpu: &CpuBudget, skipped: &mut Vec<String>) -> NativeSets {
    let manifest = match Manifest::embedded() {
        Ok(m) => m,
        Err(e) => {
            skipped.push(e.to_string());
            return NativeSets::default();
        }
    };
    let root = Path::new(&t.models_dir);
    let mut out = NativeSets {
        cpu_threads: cpu.cap(usize::try_from(t.cpu_threads).unwrap_or(1)),
        ..NativeSets::default()
    };
    let lists = [
        (Role::Classify, &t.classify),
        (Role::Rerank, &t.rerank),
        (Role::Embed, &t.embed),
    ];
    for (role, names) in lists {
        for name in names {
            match verified_set(&manifest, root, name) {
                Ok((dir, info, license)) => out.encoders.push((
                    role,
                    EncoderSpec {
                        set: name.clone(),
                        info,
                        dir,
                        license,
                        class: eviction_class(role),
                    },
                )),
                Err(reason) => skipped.push(reason),
            }
        }
    }
    for name in &t.ner {
        match verified_set(&manifest, root, name) {
            Ok((dir, info, license)) => out.ners.push(EncoderSpec {
                set: name.clone(),
                info,
                dir,
                license,
                class: eviction_class(Role::Ner),
            }),
            Err(reason) => skipped.push(reason),
        }
    }
    if !t.spacy.is_empty() {
        let wheel = manifest
            .set(&t.spacy)
            .ok()
            .and_then(|s| s.files.first().map(|f| f.name.clone()));
        match (verified_set(&manifest, root, &t.spacy), wheel) {
            (Ok((dir, info, _)), Some(file)) => {
                out.spacy = Some((
                    dir.join(file),
                    ModelInfo {
                        id: "spacy/en_core_web_sm".into(),
                        revision: info.revision,
                    },
                ));
            }
            (Err(reason), _) => skipped.push(reason),
            (Ok(_), None) => skipped.push(format!("model set `{}` lists no file", t.spacy)),
        }
    }
    if !t.punkt_dir.is_empty() {
        out.punkt = Some(t.punkt_dir.clone().into());
    }
    out
}

/// The host as a "card": the encoders run on the CPU backend and their memory is RAM, so
/// the governor's budget is a bookkeeping bound the registry evicts against, never a device.
struct HostMemory;

impl VramProbe for HostMemory {
    fn mem_info(&self) -> Result<(u64, u64), GpuError> {
        Ok((u64::MAX / 4, u64::MAX / 4))
    }
}

/// The host governor and registry of a CPU deployment.
fn host_registry(ctx: &RouteCtx<'_>) -> Result<(Arc<EvictingGovernor>, ModelRegistry), String> {
    let budget = VramBudget {
        vram_budget_mb: 1 << 30,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let governor =
        Arc::new(EvictingGovernor::new(budget, Arc::new(HostMemory)).map_err(|e| e.to_string())?);
    let registry = ModelRegistry::new(
        Arc::clone(&governor),
        Arc::new(SystemClock),
        RegistrySettings::from_config(&ctx.settings.config),
    );
    Ok((governor, registry))
}

/// The encoder pool of `[text]`: on the process's card (its one governor and registry, opened
/// here when no registration before it did, and the models volume's tune file) or on the host.
fn pool(ctx: &RouteCtx<'_>, card: &mut Option<CardLedger>) -> Result<EncoderPool, String> {
    let c = &ctx.settings.config;
    let t = &c.text;
    let (governor, registry, placement): (_, _, Arc<dyn Placement>) = match t.device {
        TextDevice::Cuda => {
            if card.is_none() {
                *card = Some(CardLedger::open(c, ctx.metrics)?);
            }
            let card = card
                .as_ref()
                .ok_or_else(|| "the card ledger did not open".to_owned())?;
            // The tune file lives under the models volume, the parent of the engine's root.
            let volume = Path::new(&t.models_dir).parent().map(Path::to_path_buf);
            let placement = CudaPlacement::new(0, card.governor.clone(), volume);
            (
                card.governor.clone(),
                card.registry.clone(),
                Arc::new(placement),
            )
        }
        TextDevice::Cpu => {
            let (g, r) = host_registry(ctx)?;
            // The encoders share the `[text]` CPU pool's size, capped by the `[cpu]` budget; the
            // pool's threads inherit the niceness the process lowered itself to.
            let threads = ctx
                .settings
                .cpu
                .cap(usize::try_from(t.cpu_threads).unwrap_or(1));
            let placement = CpuPlacement::with_threads(threads)
                .map_err(|e| format!("the CPU encoder pool: {e}"))?;
            (g, r, Arc::new(placement))
        }
    };
    let settings = PoolSettings {
        max_batch: t.max_batch,
        max_queue_delay: Duration::from_micros(t.max_queue_delay_us.into()),
        queue_size: usize::try_from(t.queue_size).unwrap_or(usize::MAX),
        backfill_min_share: c.admission.backfill_min_share,
        idle_evict: (t.idle_evict_s > 0).then(|| Duration::from_secs(t.idle_evict_s)),
    };
    Ok(EncoderPool::new(
        registry,
        governor,
        placement,
        Arc::new(SystemClock),
        (settings, Arc::clone(ctx.metrics)),
    ))
}

/// The native backends of `[text]` for the roles this process serves, leasing from `card`
/// (the ledger an earlier registration opened, or one opened here and left in it). Nothing is
/// loaded on the card yet: every encoder loads on its first call.
#[must_use]
pub fn native_backends(
    ctx: &RouteCtx<'_>,
    card: &mut Option<CardLedger>,
    roles: &mut RoleSet,
) -> Backends {
    let t = &ctx.settings.config.text;
    let selection = RoleSelection::from_config(&t.roles);
    let mut skipped = Vec::new();
    let sets = sets(t, &ctx.settings.cpu, &mut skipped);
    let wants_ner = selection.wants(Role::Ner) || selection.wants(Role::Pii);
    let needs_pool = sets.encoders.iter().any(|(role, _)| selection.wants(*role))
        || (wants_ner && !sets.ners.is_empty());
    let pool = if needs_pool {
        pool(ctx, card)
            .map_err(|reason| skipped.push(format!("the text encoders: {reason}")))
            .ok()
    } else {
        None
    };
    let (backends, more) = build(pool.as_ref(), &sets, &selection);
    skipped.extend(more);
    for reason in &skipped {
        tracing::warn!(%reason, "a text model is not served");
    }
    record_roles(t, &selection, &backends, &skipped, roles);
    backends
}

/// Each wanted role's models, and every configured set of it that is not served with the
/// reason it was skipped for (per-role health, [`crate::role_health`]).
fn record_roles(
    t: &TextConfig,
    selection: &RoleSelection,
    backends: &Backends,
    skipped: &[String],
    roles: &mut RoleSet,
) {
    let served = backends.roles();
    for role in Role::ALL.into_iter().filter(|r| selection.wants(*r)) {
        let label = role_label(role);
        let sets: &[String] = match role {
            Role::Classify => &t.classify,
            Role::Rerank => &t.rerank,
            Role::Embed => &t.embed,
            Role::Ner | Role::Pii => &t.ner,
            // Model-free roles: the splitter and the word lists are built into the engine.
            Role::Sentences | Role::Lexical => &[],
        };
        for set in sets {
            match skipped.iter().find(|r| names_set(r, set)) {
                Some(reason) => roles.missing(label, reason.clone()),
                None if served.contains(&role) => roles.served_by(label, set),
                None => {}
            }
        }
        if served.contains(&role) {
            roles.served(label);
        } else {
            let reasons: Vec<&str> = skipped
                .iter()
                .filter(|r| {
                    sets.iter().any(|s| names_set(r, s))
                        || matches!(role, Role::Sentences | Role::Lexical)
                })
                .map(String::as_str)
                .collect();
            roles.missing(
                label,
                if reasons.is_empty() {
                    format!("{}: no model of this role is served", role.feature())
                } else {
                    reasons.join("; ")
                },
            );
        }
    }
}

/// Whether a skip reason is about the model set `set` (`"<set>: ..."` or "``model set `<set>` ...``").
fn names_set(reason: &str, set: &str) -> bool {
    reason.starts_with(&format!("{set}:")) || reason.contains(&format!("`{set}`"))
}

/// The metric label of a text role.
const fn role_label(role: Role) -> RoleLabel {
    match role {
        Role::Classify => RoleLabel::TextClassify,
        Role::Rerank => RoleLabel::TextRerank,
        Role::Embed => RoleLabel::TextEmbed,
        Role::Ner => RoleLabel::TextNer,
        Role::Pii => RoleLabel::TextPii,
        Role::Sentences => RoleLabel::TextSentences,
        Role::Lexical => RoleLabel::TextLexical,
    }
}
