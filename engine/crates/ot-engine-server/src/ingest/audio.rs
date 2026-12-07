//! [`Ingest`] over L1-D's fetch and decode stages.
//!
//! A small adapter: it turns a request's `Source` into L1-D's `SourceSpec`, runs `FetchStage` and
//! `DecodeStage` with the job's own context (so their timings, decode facts, cancellation and
//! duration correction land where every other stage's do), asks for an **f32** spool (speakrs
//! takes the whole recording as host `&[f32]`, so the spool is mapped, never copied: plan §21
//! V6), and hands the mapped file on as host PCM.
//!
//! **The decoder child is not built yet.** Which design it takes waits on M0 rows S8 and S13, so
//! the decoder here is `PendingDecoder`: a canonical 16 kHz mono WAV under the scratch root
//! takes L1-D's WAV handoff and needs no child, and anything else is refused with the same typed
//! refusal as an engine without ingest (`FAILED_PRECONDITION`, [`super::unavailable`]). When the
//! child lands, `PendingDecoder` and the mapping in `refusal` go, and the child is built with
//! `crate::decode_settings::child_settings` (`require_sandbox: true`, always).

use std::ops::{Deref, Range};
use std::sync::Arc;
use std::time::Duration;

use ot_engine_audio::decoder::{DecodeRequest, DecodeSession, Decoder};
use ot_engine_audio::errors::{DecodeError, text};
use ot_engine_audio::ingest::{
    DecodeParams, Decoded, Ingest as AudioStages, IngestConfig, SourceSpec,
};
use ot_engine_audio::source::{HttpTimeouts, MediaSource};
use ot_engine_audio::spool::{F32Map, PcmError, PcmFormat, PcmRead, SpoolDir};
use ot_engine_audio::stage::{DecodeStage, FetchInput, FetchStage};
use ot_engine_audio::waveform::WAVEFORM_SAMPLE_RATE;
use ot_engine_config::EngineConfig;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{AudioSeconds, EngineError, JobCtx, Stage, UserMessage};
use ot_engine_proto::v1 as pb;

use super::{BoxFuture, Ingest, Ingested, unavailable};
use crate::grpc::convert::DEFAULT_DEADLINE;

/// HTTP bounds of a presigned-URL fetch (not configurable yet; the job's deadline still ends it).
const HTTP: HttpTimeouts = HttpTimeouts {
    connect: Duration::from_secs(5),
    read: Duration::from_secs(30),
    total: Duration::from_secs(900),
    max_retries: 2,
};
/// How long a decode waits for room in the spool directory.
const SPOOL_WAIT: Duration = Duration::from_secs(30);

/// Refuses every decode that needs the child.
struct PendingDecoder;

impl Decoder for PendingDecoder {
    fn start(
        &self,
        _req: DecodeRequest,
        _source: Arc<dyn MediaSource>,
    ) -> Result<DecodeSession, DecodeError> {
        Err(DecodeError::Unsupported)
    }
}

/// The recording as host PCM: the mapped f32 spool, and the decode record that keeps the
/// `ot_engine_host_pcm_bytes` gauge honest while it is held.
struct Recording {
    map: F32Map,
    decoded: Decoded,
}

impl PcmRead for Recording {
    fn watermark(&self) -> u64 {
        PcmRead::watermark(&self.decoded.spool)
    }

    fn is_complete(&self) -> bool {
        PcmRead::is_complete(&self.decoded.spool)
    }

    fn read_f32(&self, range: Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        PcmRead::read_f32(&self.decoded.spool, range, out)
    }

    fn read_s16(&self, range: Range<u64>, out: &mut [i16]) -> Result<(), PcmError> {
        PcmRead::read_s16(&self.decoded.spool, range, out)
    }
}

impl Deref for Recording {
    type Target = [f32];

    fn deref(&self) -> &[f32] {
        &self.map
    }
}

/// Fetch and decode through L1-D's stages.
pub struct AudioIngest {
    fetch: FetchStage,
    decode: DecodeStage,
}

impl AudioIngest {
    /// Builds the ingest from the engine configuration, creating the spool directory.
    ///
    /// # Errors
    ///
    /// The reason the spool directory cannot be used.
    pub fn from_config(cfg: &EngineConfig, metrics: Arc<EngineMetrics>) -> Result<Self, String> {
        let spool_dir = std::path::PathBuf::from(&cfg.scratch.spool_dir);
        std::fs::create_dir_all(&spool_dir).map_err(|e| {
            format!(
                "cannot create scratch.spool_dir {}: {e}",
                spool_dir.display()
            )
        })?;
        let ingest_cfg = IngestConfig {
            scratch_root: cfg.scratch.root.clone().into(),
            upload_root: Some(cfg.openai.upload_dir.clone().into()),
            ssrf: Arc::new(crate::decode_settings::ssrf_policy(&cfg.decode)),
            http: HTTP,
            object_store: None,
            min_rt_factor: cfg.decode.min_rt_factor,
            unknown_duration: AudioSeconds(cfg.admission.unknown_duration_s as f64),
            address_space_mib: u32::try_from(cfg.decode.address_space_mib).unwrap_or(u32::MAX),
            wall_clock: DEFAULT_DEADLINE,
            // The f32 spool is the bound: a recording that does not fit the spool budget does
            // not fit the engine.
            max_samples: cfg.scratch.spool_max_bytes / PcmFormat::F32.bytes_per_sample(),
        };
        let spool = SpoolDir::new(spool_dir, cfg.scratch.spool_max_bytes, SPOOL_WAIT);
        let stages = Arc::new(AudioStages::new(
            ingest_cfg,
            Arc::new(PendingDecoder),
            spool,
            metrics,
        ));
        Ok(Self {
            fetch: FetchStage::new(Arc::clone(&stages)),
            decode: DecodeStage::new(stages),
        })
    }
}

/// `Source` to L1-D's `SourceSpec`.
fn spec_of(source: &pb::Source) -> Result<SourceSpec, EngineError> {
    match &source.location {
        Some(pb::source::Location::ScratchPath(p)) => Ok(SourceSpec::ScratchPath(p.into())),
        Some(pb::source::Location::PresignedUrl(u)) => Ok(SourceSpec::PresignedUrl(u.clone())),
        Some(pb::source::Location::S3(o)) => Ok(SourceSpec::Object {
            key: o.key.clone(),
            version: o.version_id.clone(),
        }),
        None => Err(EngineError::InvalidArgument(UserMessage(
            "the source has no location".into(),
        ))),
    }
}

/// A decode that needed the child is the engine's missing capability, not the user's file.
fn refusal(e: EngineError) -> EngineError {
    match &e {
        EngineError::InvalidArgument(m) if m.0 == text::UNSUPPORTED => unavailable(),
        _ => e,
    }
}

fn waveforms(decoded: &Decoded) -> std::collections::BTreeMap<String, pb::WaveformResolution> {
    decoded
        .waveforms
        .iter()
        .map(|w| {
            let name = match w.resolution {
                500 => "small",
                1000 => "medium",
                _ => "large",
            };
            (
                name.to_owned(),
                pb::WaveformResolution {
                    data: w.data.iter().map(|b| u32::from(*b)).collect(),
                    samples: u32::try_from(w.data.len()).unwrap_or(u32::MAX),
                    duration: w.duration_s,
                    sample_rate: WAVEFORM_SAMPLE_RATE,
                },
            )
        })
        .collect()
}

impl Ingest for AudioIngest {
    fn serves_waveform(&self) -> bool {
        true
    }

    fn ingest<'a>(
        &'a self,
        ctx: &'a JobCtx,
        source: &'a pb::Source,
        audio_stream_index: Option<u32>,
        want_waveform: bool,
    ) -> BoxFuture<'a, Result<Ingested, EngineError>> {
        Box::pin(async move {
            let input = FetchInput {
                spec: spec_of(source)?,
                params: DecodeParams {
                    audio_stream_index: audio_stream_index.unwrap_or(0),
                    declared_duration: None,
                    spool_format: PcmFormat::F32,
                },
            };
            let fetched = self.fetch.run(ctx, input).await?;
            let decoded = self.decode.run(ctx, fetched).await.map_err(refusal)?;
            let map = decoded
                .spool
                .map_f32()
                .map_err(|e| EngineError::Internal(format!("cannot map the spool: {e}")))?;
            let waveform = if want_waveform {
                waveforms(&decoded)
            } else {
                Default::default()
            };
            Ok(Ingested {
                pcm: Arc::new(Recording { map, decoded }),
                waveform,
            })
        })
    }
}
