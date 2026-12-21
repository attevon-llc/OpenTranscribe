//! Starting the backend (plan `v080_whisper_loader_and_batch_invariance` sections 6.2 and 6.3):
//! the device thread, then the model's place (registered with the card's registry, loaded now
//! when pinned; or loaded once, now, outside it), then the runner that drives it.

use std::sync::Arc;

use ot_engine_gpu::batcher::BatcherCore;
use ot_engine_gpu::runner::ModelRunner;
use ot_engine_gpu::{
    ClassCap, Group, Keep, ModelId, ModelRegistry, ModelSpec, Residency, SystemClock,
};

use super::device::{self, Setup, WhisperDevice};
use super::exec::{Kind, OnFault, Work};
use super::loader::{LoadedWhisper, WhisperLoader};
use super::proxy::{Proxy, Residence};
use super::resident::{Device, DeviceLink, DeviceThread, LOAD_POLL, LOAD_TIMEOUT};
use super::{NativeConfig, NativeResidence};
use crate::error::AsrError;

/// The registry's exclusive group of the Whisper models ([`ModelRegistry::register_exclusive`]):
/// the deployment's chosen model is the one the idle reaper keeps ([`Keep::Chosen`]).
pub const WHISPER_GROUP: Group = Group::new("whisper", Keep::Chosen);

/// A started backend's threads.
pub(super) struct Launched {
    pub(super) link: Arc<DeviceLink>,
    pub(super) device: DeviceThread,
    pub(super) runner: ModelRunner<Work, Kind>,
    /// The card's registry and the model's id in it: submissions count as its work there.
    pub(super) registry: Option<(ModelRegistry, ModelId)>,
}

/// Starts the device thread over `wrap` of the model's frame builder, places the model and
/// starts its runner. On any error every thread started here is stopped again.
pub(super) fn launch<D: Device>(
    id: ModelId,
    config: &NativeConfig,
    setup: Setup,
    wrap: impl FnOnce(WhisperDevice) -> D,
    on_fault: OnFault,
) -> Result<Launched, AsrError> {
    let feed = Arc::clone(&setup.feed);
    let sizing = device::LaneSizing::new(&setup).map_err(AsrError::ModelMissing)?;
    let (link, device) = DeviceLink::spawn(wrap(WhisperDevice::new(setup)), on_fault)
        .map_err(|e| AsrError::Backend(format!("the device thread did not start: {e}")))?;
    let (residence, room) = match place(&id, &config.residence, &link, sizing) {
        Ok(placed) => placed,
        Err(e) => {
            stop(&link, device);
            return Err(e);
        }
    };
    let registry = match &residence {
        Residence::Registry { registry, id } => Some((registry.clone(), id.clone())),
        Residence::Fixed => None,
    };
    // The card's live gate caps this model's batches while a live session is open; a model
    // outside any registry has no card to share and runs ungated.
    let gate = registry
        .as_ref()
        .map_or_else(Arc::default, |(registry, _)| registry.live_gate());
    let mut proxy = Proxy::new(residence, Arc::clone(&link), room);
    let runner = match ModelRunner::spawn_continuous(
        id,
        BatcherCore::new(config.batcher.clone(), ClassCap::default()),
        gate,
        Arc::new(SystemClock),
        move |driver| driver.drive(&mut proxy),
    ) {
        Ok(runner) => runner,
        Err(e) => {
            stop(&link, device);
            return Err(AsrError::Backend(format!(
                "the model runner did not start: {e}"
            )));
        }
    };
    feed.attach(runner.handle());
    Ok(Launched {
        link,
        device,
        runner,
        registry,
    })
}

/// Where the model lives, and the decode lane's room when it is already loaded.
///
/// A pinned model is loaded here through the registry, bounded by `admission.load_wait_s` and the
/// loader's `LOAD_TIMEOUT`. A model that registered but did not load stays registered (the
/// registry has no deregister); its loader then answers that the device thread is gone.
fn place(
    id: &ModelId,
    residence: &NativeResidence,
    link: &Arc<DeviceLink>,
    sizing: device::LaneSizing,
) -> Result<(Residence, u32), AsrError> {
    let NativeResidence::Registry {
        registry,
        residency,
        class,
    } = residence
    else {
        let room = link
            .load(None, LOAD_TIMEOUT)
            .map_err(|e| AsrError::ModelMissing(e.to_string()))?;
        return Ok((Residence::Fixed, room));
    };
    let spec = ModelSpec {
        id: id.clone(),
        residency: *residency,
        loader: Arc::new(WhisperLoader::new(Arc::clone(link), sizing)),
    };
    // Every Whisper model on the card is one exclusive group: the model a job asks for is the
    // one that stays loaded, and the one before is given back once idle (the app's model choice
    // takes effect without a restart).
    registry
        .register_exclusive(spec, *class, WHISPER_GROUP)
        .map_err(|e| AsrError::Backend(e.to_string()))?;
    let mut room = 1;
    if *residency == Residency::Pinned {
        let handle = registry.acquire_waiting(id, registry.now(), LOAD_POLL)?;
        if let Some(loaded) = handle.model().as_any().downcast_ref::<LoadedWhisper>() {
            room = loaded.room;
        }
    }
    let residence = Residence::Registry {
        registry: registry.clone(),
        id: id.clone(),
    };
    Ok((residence, room))
}

/// Stops a device thread that will serve nobody, waiting at most `LOAD_TIMEOUT`.
pub(super) fn stop(link: &DeviceLink, device: DeviceThread) {
    link.stop();
    if let Err(e) = device.join(LOAD_TIMEOUT) {
        tracing::error!(error = %e, "the Whisper device thread did not stop");
    }
}
