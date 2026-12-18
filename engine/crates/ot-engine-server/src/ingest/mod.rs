//! The seam to fetching and decoding media: [`audio`] is the audio crate's implementation of it.
//!
//! Everything that starts from a recording (a diarization job, `Embed` with a
//! `source`) gets its samples from an [`Ingest`]. [`audio::AudioIngest`] implements it over
//! the audio crate's fetch and decode stages and `PcmSpool`; tests substitute a fake. `Embed` with
//! inline samples needs none.

pub mod audio;

use std::collections::BTreeMap;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

use ot_engine_audio::spool::PcmRead;
use ot_engine_core::{EngineError, JobCtx, UserMessage};
use ot_engine_diar::HostPcm;
use ot_engine_proto::v1 as pb;

/// A boxed future, so [`Ingest`] can be used as a trait object.
pub type BoxFuture<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

/// A decoded recording, read whole (diarization takes `&[f32]`) or by range (the VAD scan and
/// speech recognition read windows, as s16 for Whisper). Both views are the one host copy.
pub trait JobPcm: HostPcm + PcmRead {}

impl<T: HostPcm + PcmRead> JobPcm for T {}

/// What an ingest calls with the job's spool the moment the decoder starts filling it, so a
/// consumer that follows the writer (the VAD scan) can start before the decode ends. It reads
/// below the watermark and ends when the writer finishes or is dropped.
pub(crate) type PcmTap = Box<dyn FnOnce(Arc<dyn PcmRead>) + Send + Sync>;

/// What a job asks of its decode beyond the source.
#[derive(Default)]
pub struct IngestAsk {
    /// The audio stream to decode; `None` is the first.
    pub audio_stream_index: Option<u32>,
    /// Whether the waveform peaks are wanted (honoured when [`Ingest::serves_waveform`]).
    pub want_waveform: bool,
    /// Called once with the spool as soon as it exists, never when the source is already decoded.
    pub tap: Option<PcmTap>,
}

impl std::fmt::Debug for IngestAsk {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("IngestAsk")
            .field("audio_stream_index", &self.audio_stream_index)
            .field("want_waveform", &self.want_waveform)
            .field("tap", &self.tap.is_some())
            .finish()
    }
}

/// A decoded recording.
pub struct Ingested {
    /// 16 kHz mono samples (a mapped `PcmSpool` in production).
    pub pcm: Arc<dyn JobPcm>,
    /// Waveform peaks by resolution name, when they were asked for and computed.
    pub waveform: BTreeMap<String, pb::WaveformResolution>,
}

impl std::fmt::Debug for Ingested {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Ingested").finish_non_exhaustive()
    }
}

/// Fetches and decodes a source to host PCM.
pub trait Ingest: Send + Sync + 'static {
    /// Whether `want_waveform` is honoured (the feature `result.waveform`).
    fn serves_waveform(&self) -> bool {
        false
    }

    /// Reads `source`, decodes the chosen audio stream, and corrects the job's charged duration
    /// to the decoded one with [`JobCtx::correct_duration`].
    fn ingest<'a>(
        &'a self,
        ctx: &'a JobCtx,
        source: &'a pb::Source,
        ask: IngestAsk,
    ) -> BoxFuture<'a, Result<Ingested, EngineError>>;
}

/// The refusal for a request that needs media decoding when no ingest is registered.
#[must_use]
pub(crate) fn unavailable() -> EngineError {
    EngineError::FailedPrecondition(
        "this engine build has no media ingest: decoding is not available".into(),
    )
}

/// Little-endian f32 samples from request bytes.
///
/// # Errors
///
/// `InvalidArgument` when the length is not a multiple of four or a sample is not finite.
pub(crate) fn f32le_samples(bytes: &[u8]) -> Result<Vec<f32>, EngineError> {
    let chunks = bytes.chunks_exact(4);
    if !chunks.remainder().is_empty() {
        return Err(invalid("the samples are not a whole number of f32 values"));
    }
    let samples: Vec<f32> = chunks
        .map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]]))
        .collect();
    if samples.iter().any(|s| !s.is_finite()) {
        return Err(invalid("the samples contain a value that is not finite"));
    }
    Ok(samples)
}

/// An `InvalidArgument` with a message safe to show.
#[must_use]
pub(crate) fn invalid(message: &str) -> EngineError {
    EngineError::InvalidArgument(UserMessage(message.to_owned()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn samples_round_trip_and_bad_input_is_refused() {
        let bytes: Vec<u8> = [0.5_f32, -1.0]
            .iter()
            .flat_map(|f| f.to_le_bytes())
            .collect();
        assert_eq!(f32le_samples(&bytes).unwrap_or_default(), vec![0.5, -1.0]);
        assert!(f32le_samples(&bytes[..7]).is_err());
        assert!(f32le_samples(&f32::NAN.to_le_bytes()).is_err());
    }
}
