//! The Whisper slot's VRAM lease, sized from the model's own dimensions instead of read from
//! hand-kept profile rows.
//!
//! This crate is pure and depends on no engine crate (`ot-engine-server/tests/layering.rs`), so it
//! cannot read an export or compute `ot_whisper::residency::resident_bytes`. The caller can: it
//! passes a [`WhisperSizer`] to [`crate::load_with`], and the loader asks it for the slot's lease
//! once the layers are merged (the lane shape and the export's directory come from them).
//! `config check` and `serve` pass the same sizer, so a figure `config check` prints is the one the
//! card's registry leases at start.

use crate::live_schema::LiveCommitPolicy;
use crate::resolvable::Resolvable;
use crate::schema::{AsrRuntime, EngineConfig, NativeDevice, WhisperModelConfig};

/// What the card holds of a Whisper slot's model, MiB rounded up.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WhisperLease {
    /// The FP16 weights.
    pub weights_mb: u64,
    /// The whole resident model at the slot's decode lane: weights, lanes, log-mel batch.
    pub largest_mb: u64,
    /// The whole resident model at a decode lane of one group: the least it can be served in.
    pub smallest_mb: u64,
}

impl WhisperLease {
    /// `models.<whisper slot>.vram.workspace_mb`: the largest lease less the weights.
    #[must_use]
    pub const fn workspace_mb(&self) -> u64 {
        self.largest_mb.saturating_sub(self.weights_mb)
    }
}

/// Sizes a Whisper slot from its export. Implemented outside this crate, over the model's
/// dimensions (`ot_engine_asr::whisper::native::lease`).
pub trait WhisperSizer {
    /// The lease of the model `slot` names, with its decode lane (`native.lane`), when the lane
    /// reads its windows from the device PCM arena (`device_input`) or from host features, and
    /// with capture rows for decode capture (`decode_capture`: live AlignAtt) or without.
    ///
    /// # Errors
    /// Why the slot cannot be sized: no export at `native.dir`, or one that is not a Whisper export.
    fn size(
        &self,
        slot: &WhisperModelConfig,
        device_input: bool,
        decode_capture: bool,
    ) -> Result<WhisperLease, String>;
}

/// Where the Whisper figures of a loaded configuration come from.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub enum WhisperLeaseSource {
    /// The profile's `vram` rows: no sizer was passed, or the slot is not on the card.
    #[default]
    Rows,
    /// The model's dimensions: the rows were replaced by these figures.
    Dimensions(WhisperLease),
    /// A sizer was passed but could not size the slot; the profile's rows stand, for this reason.
    Unsized(String),
}

impl WhisperLeaseSource {
    /// The lease, when it came from the dimensions.
    #[must_use]
    pub(crate) const fn lease(&self) -> Option<&WhisperLease> {
        match self {
            Self::Dimensions(lease) => Some(lease),
            Self::Rows | Self::Unsized(_) => None,
        }
    }
}

/// Whether the slot's lane reads its windows from the device PCM arena, as the loader decides it
/// (`ot-engine-server`'s `asr::load::pcm_arena`): an arena is configured and the model is on the
/// card.
pub(crate) fn device_input(config: &EngineConfig) -> bool {
    config.gpu.pcm_arena_mb > 0
        && config.models.whisper_large_v3_turbo.native.device == NativeDevice::Cuda
}

/// Whether the slot's lane keeps capture rows for decode capture: live Whisper has re-decode
/// slots and commits by AlignAtt, which reads the decoder's attention as it decodes. Batch
/// alignment runs in passes with their own buffers and needs none.
pub(crate) fn decode_capture(config: &EngineConfig) -> bool {
    config.live.max_redecode_sessions.whisper > 0
        && config.live.redecode.whisper.commit_policy == LiveCommitPolicy::AlignAtt
}

impl EngineConfig {
    /// Whether the Whisper slot's lane keeps capture rows for decode capture: live Whisper has
    /// re-decode slots and commits by AlignAtt, which reads the decoder's attention as it decodes.
    #[must_use]
    pub fn decode_capture(&self) -> bool {
        decode_capture(self)
    }
}

/// Whether the slot holds VRAM at all: the native runtime on the card.
pub(crate) fn on_the_card(slot: &WhisperModelConfig) -> bool {
    slot.backend == AsrRuntime::Native && slot.native.device == NativeDevice::Cuda
}

/// Size the slot with `sizer` and put the figures in its `vram` rows.
pub(crate) fn apply(
    config: &mut EngineConfig,
    sizer: Option<&dyn WhisperSizer>,
) -> WhisperLeaseSource {
    let Some(sizer) = sizer.filter(|_| on_the_card(&config.models.whisper_large_v3_turbo)) else {
        return WhisperLeaseSource::Rows;
    };
    let (input, capture) = (device_input(config), decode_capture(config));
    let slot = &mut config.models.whisper_large_v3_turbo;
    match sizer.size(slot, input, capture) {
        Ok(lease) => {
            slot.vram.weights_mb = Resolvable::Value(lease.weights_mb);
            slot.vram.workspace_mb = Resolvable::Value(lease.workspace_mb());
            WhisperLeaseSource::Dimensions(lease)
        }
        Err(why) => WhisperLeaseSource::Unsized(why),
    }
}
