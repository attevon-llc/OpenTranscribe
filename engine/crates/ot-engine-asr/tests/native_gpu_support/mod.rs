//! What the native backend's real-card tests share: their environment, the real turbo export
//! with its tokenizer, and the card, selected as the engine selects it (host card 0 refused).
//! A missing variable fails the test: a skip is never silent.

use std::os::unix::fs::symlink;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_asr::whisper::native::TOKENIZER_FILE;
use ot_engine_gpu::{
    CudaDevice, DeviceSelection, EvictingGovernor, ModelRegistry, RegistrySettings, SystemClock,
    VramBudget, VramProbe,
};

use crate::native_support::Res;

/// Why a real-card test cannot run without its environment.
pub(crate) const PENDING: &str = "needs a real GPU, the turbo export and its tokenizer";

/// The environment variable `name`, or the test's failure naming it.
pub(crate) fn var(name: &str) -> Res<String> {
    std::env::var(name).map_err(|_| format!("{PENDING}: set {name}").into())
}

/// The number in `name`, or `default` when it is unset.
pub(crate) fn number(name: &str, default: u64) -> Res<u64> {
    match std::env::var(name) {
        Ok(v) => v.parse().map_err(|e| format!("{name}={v}: {e}").into()),
        Err(_) => Ok(default),
    }
}

/// The native export and the tokenizer side by side, as the backend loads them: the weights stay
/// where they are, linked into a scratch directory.
pub(crate) fn model_dir() -> Res<tempfile::TempDir> {
    let src = PathBuf::from(var("OT_ENGINE_TEST_WHISPER_DIR")?);
    let tokenizer = PathBuf::from(var("OT_ENGINE_TEST_WHISPER_TOKENIZER")?);
    let dir = tempfile::tempdir()?;
    for name in ["manifest.json", "weights.safetensors"] {
        symlink(src.join(name), dir.path().join(name))?;
    }
    symlink(tokenizer, dir.path().join(TOKENIZER_FILE))?;
    Ok(dir)
}

/// The card of `OT_ENGINE_TEST_GPU_ORDINAL`, checked against `OT_ENGINE_TEST_GPU_HOST_INDEX`
/// when that is set, exactly as the engine selects it, refusing the cards `OT_FORBIDDEN_GPUS`
/// names (unset = none).
pub(crate) fn open_card() -> Res<Arc<CudaDevice>> {
    let ordinal = u32::try_from(number("OT_ENGINE_TEST_GPU_ORDINAL", u64::MAX)?)
        .map_err(|_| format!("{PENDING}: set OT_ENGINE_TEST_GPU_ORDINAL"))?;
    let mut selection = DeviceSelection::new(ordinal);
    if let Ok(host) = std::env::var("OT_ENGINE_TEST_GPU_HOST_INDEX") {
        selection.declared = Some(ot_engine_gpu::CardRef::HostIndex(host.parse()?));
    }
    let forbidden: Vec<_> = ot_engine_core::gpu_guard::forbidden_host_cards(
        std::env::var(ot_engine_core::gpu_guard::FORBIDDEN_GPUS_VAR)
            .ok()
            .as_deref(),
    )?
    .into_iter()
    .map(ot_engine_gpu::CardRef::HostIndex)
    .collect();
    let selected = selection.resolve_system_refusing(&forbidden)?;
    eprintln!("card: {}", selected.card());
    Ok(Arc::new(CudaDevice::open(&selected)?))
}

/// A registry over the card's governor, budgeted by `OT_ENGINE_TEST_BUDGET_MB` (default 5120).
pub(crate) fn registry_on(probe: Arc<dyn VramProbe>) -> Res<ModelRegistry> {
    let budget = VramBudget {
        vram_budget_mb: number("OT_ENGINE_TEST_BUDGET_MB", 5120)?,
        headroom_mb: 256,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    Ok(ModelRegistry::new(
        Arc::new(EvictingGovernor::new(budget, probe)?),
        Arc::new(SystemClock),
        RegistrySettings {
            min_residency: Duration::ZERO,
            load_wait: Duration::from_secs(60),
            load_order: Vec::new(),
        },
    ))
}
