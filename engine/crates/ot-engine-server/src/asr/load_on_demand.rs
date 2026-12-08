//! The on-demand Whisper models of `[models.whisper-large-v3-turbo.native.on_demand]`: every other
//! Whisper model the engine serves beside its slot's, each started as a lazy model of the card's
//! registry. Starting one verifies its export and leases nothing; its first job's first batch
//! leases `ot_whisper::residency::resident_bytes` of its lane (the slot's lane shape) from the
//! card's budget, evicting idle models for the room or refusing the job with `device_bytes`, and
//! the registry evicts it once idle like any lazy model. Only on the card: the CPU backend serves
//! the slot's model alone.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use ot_engine_asr::whisper::native::{
    Budget, EngineObserver, NativeConfig, NativeDevice, NativeResidence, NativeWhisper,
};
use ot_engine_config::{NativeDevice as CfgDevice, NativeWeights, Residency};
use ot_engine_core::Class;
use ot_engine_gpu::batcher::BatcherConfig;
use ot_engine_gpu::registry::residency;

use super::load::{check_export, lane_sizes};
use super::recognise::{Served, WhisperModel};
use super::select::{model_name, select_id};
use super::{PROVIDER, SLOT};
use crate::gpu_glue::CardLedger;
use crate::models::export::served_dir;
use crate::routes::RouteCtx;

/// What [`load`] started, and why each model it did not is not served.
#[derive(Debug, Default)]
pub(super) struct Loaded {
    /// The models started, in the configuration's order.
    pub models: Vec<WhisperModel>,
    /// One reason per model not served.
    pub skipped: Vec<String>,
}

/// Starts every on-demand model of the configuration but the slot's own, on `card`.
pub(super) fn load(ctx: &RouteCtx<'_>, card: Option<&CardLedger>) -> Loaded {
    let cfg = &ctx.settings.config;
    let slot = &cfg.models.whisper_large_v3_turbo;
    let wanted: Vec<(&String, &String)> = slot
        .native
        .on_demand
        .iter()
        .filter(|(id, _)| **id != slot.native.model)
        .collect();
    let mut loaded = Loaded::default();
    if wanted.is_empty() {
        return loaded;
    }
    let Some(card) = card.filter(|_| slot.native.device == CfgDevice::Cuda) else {
        loaded.skipped.push(
            "the on-demand Whisper models run on the card; the CPU serves the slot's model".into(),
        );
        return loaded;
    };
    for (id, dir) in wanted {
        match start(ctx, card, id, Path::new(dir)) {
            Ok(model) => loaded.models.push(model),
            Err(reason) => loaded.skipped.push(format!("{id}: {reason}")),
        }
    }
    loaded
}

/// One on-demand model: its export verified, registered lazily with the card's registry.
fn start(
    ctx: &RouteCtx<'_>,
    card: &CardLedger,
    id: &str,
    dir: &Path,
) -> Result<WhisperModel, String> {
    let cfg = &ctx.settings.config;
    let slot = &cfg.models.whisper_large_v3_turbo;
    let selected = select_id(id)?;
    let dir = served_dir(dir, NativeWeights::F16)?;
    check_export(&selected, &dir)?;
    let batcher = BatcherConfig::from_config(
        &selected.descriptor.engine_id,
        &slot.batching,
        cfg.admission.backfill_min_share,
    )
    .map_err(|e| e.to_string())?;
    let budget = Budget {
        observer: Arc::new(EngineObserver::new(selected.label, Arc::clone(ctx.metrics))),
        tune: (!slot.native.tune_volume.is_empty())
            .then(|| PathBuf::from(&slot.native.tune_volume)),
        // The slot's DevicePcm arena is its own; an on-demand model featurises on the host.
        pcm_arena: None,
    };
    let latch = ctx.readiness.fault_latch();
    let name = id.to_owned();
    let whisper = NativeWhisper::start(
        selected.descriptor.clone(),
        &NativeConfig {
            dir: dir.clone(),
            device: NativeDevice::Cuda {
                graphs: slot.native.graphs,
            },
            sizes: lane_sizes(slot)?,
            batcher,
            budget,
            residence: NativeResidence::Registry {
                registry: card.registry.clone(),
                residency: residency(Residency::Lazy),
                class: Class::Interactive,
            },
        },
        Arc::new(move |reason| {
            latch.trip(format!("native Whisper {name}: {reason}"));
        }),
    )
    .map_err(|e| format!("{}: {e}", dir.display()))?;
    let model = model_name(
        &selected.descriptor,
        &whisper.text().manifest().source.revision,
    );
    tracing::info!(%model, slot = SLOT, "an on-demand Whisper model is ready");
    let whisper = Arc::new(whisper);
    Ok(WhisperModel::new(
        whisper.clone(),
        whisper,
        Served {
            provider: PROVIDER.to_owned(),
            model,
        },
    ))
}
