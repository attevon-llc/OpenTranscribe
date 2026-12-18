//! [`Ingest`] over the audio crate's fetch and decode stages.
//!
//! A small adapter: it turns a request's `Source` into the audio crate's `SourceSpec`, runs
//! `FetchStage` and `DecodeStage` with the job's own context (so their timings, decode facts,
//! cancellation and duration correction land where every other stage's do), asks for an **f32**
//! spool (speakrs takes the whole recording as host `&[f32]`, so the spool is mapped, never
//! copied), and hands the mapped file on as host PCM.
//!
//! Media that is not a canonical scratch WAV is decoded by the sandboxed ffmpeg child
//! ([`FfmpegDecoder`], decision record DR-4). Before the first decode the configured ffmpeg is
//! checked against the pin ([`verify`]); a wrong binary refuses every decode with
//! `FAILED_PRECONDITION` naming the problem, never decodes differently.

use std::ops::{Deref, Range};
use std::sync::Arc;
use std::time::Duration;

use ot_engine_audio::decoder::DecodeLimits;
use ot_engine_audio::ffmpeg::decode::FfmpegDecoder;
use ot_engine_audio::ffmpeg::runner::{Limits, Runner};
use ot_engine_audio::ffmpeg::verify::{Verified, VerifyError, verify};
use ot_engine_audio::ingest::{
    DecodeParams, Decoded, Ingest as AudioStages, IngestConfig, JobHandle, SourceSpec,
};
use ot_engine_audio::source::{HttpTimeouts, MediaSource};
use ot_engine_audio::spool::{F32Map, PcmError, PcmFormat, PcmRead, SpoolDir};
use ot_engine_audio::stage::{DecodeStage, FetchInput, FetchStage};
use ot_engine_audio::waveform::WAVEFORM_SAMPLE_RATE;
use ot_engine_config::EngineConfig;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{AudioSeconds, EngineError, JobCtx, Stage, UserMessage};
use ot_engine_proto::v1 as pb;

use super::{BoxFuture, Ingest, IngestAsk, Ingested};
use crate::grpc::convert::DEFAULT_DEADLINE;

/// HTTP bounds of a presigned-URL fetch (not configurable yet; the job's deadline still ends it).
pub(crate) const HTTP: HttpTimeouts = HttpTimeouts {
    connect: Duration::from_secs(5),
    read: Duration::from_secs(30),
    total: Duration::from_secs(900),
    max_retries: 2,
};
/// How long a decode waits for room in the spool directory.
const SPOOL_WAIT: Duration = Duration::from_secs(30);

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

/// Fetch and decode through the audio crate's stages.
pub struct AudioIngest {
    fetch: FetchStage,
    decode: DecodeStage,
    stages: Arc<AudioStages>,
    child_limits: (u32, u32),
    runner: Arc<Runner>,
    scratch_root: std::path::PathBuf,
    verified: tokio::sync::OnceCell<Result<Verified, VerifyError>>,
}

impl std::fmt::Debug for AudioIngest {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AudioIngest")
            .field("scratch_root", &self.scratch_root)
            .field("child_limits", &self.child_limits)
            .finish_non_exhaustive()
    }
}

impl AudioIngest {
    /// Builds the ingest from the engine configuration, creating the spool directory.
    ///
    /// # Errors
    ///
    /// The reason the spool directory or the `[decode]` settings cannot be used.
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
            upload_root: Some(cfg.openai_upload_dir().into()),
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
        let settings = crate::decode_settings::runner_settings(cfg).map_err(|e| e.to_string())?;
        let decode_metrics: Arc<dyn ot_engine_audio::metrics::DecodeMetrics> = metrics;
        let runner = Arc::new(Runner::with(
            settings,
            Arc::new(ot_engine_audio::child::OsSupervisor),
            Arc::clone(&decode_metrics),
        ));
        let decoder = FfmpegDecoder::new(
            Arc::clone(&runner),
            Duration::from_secs(cfg.decode.first_audio_timeout_s),
            Arc::clone(&decode_metrics),
        );
        let stages = Arc::new(AudioStages::new(
            ingest_cfg,
            Arc::new(decoder),
            spool,
            decode_metrics,
        ));
        let cpu_seconds = DecodeLimits::cpu_seconds_for(
            None,
            AudioSeconds(cfg.admission.unknown_duration_s as f64),
            cfg.decode.min_rt_factor,
        );
        let address_space_mib = u32::try_from(cfg.decode.address_space_mib).unwrap_or(u32::MAX);
        Ok(Self {
            fetch: FetchStage::new(Arc::clone(&stages)),
            decode: DecodeStage::new(Arc::clone(&stages)),
            stages,
            child_limits: (cpu_seconds, address_space_mib),
            runner,
            scratch_root: cfg.scratch.root.clone().into(),
            verified: tokio::sync::OnceCell::new(),
        })
    }

    /// The media child runner (thumbnails and renditions share its slots).
    pub(crate) fn runner(&self) -> &Arc<Runner> {
        &self.runner
    }

    /// Opens `source` the way a job's fetch stage does (scratch root, URL fence), for the `MediaService`
    /// RPCs.
    ///
    /// # Errors
    ///
    /// The fetch stage's errors (`INVALID_ARGUMENT` for a missing or forbidden source).
    pub(crate) async fn open(
        &self,
        source: &pb::Source,
        deadline: Duration,
    ) -> Result<Arc<dyn MediaSource>, EngineError> {
        let fetched = self
            .stages
            .fetch(&spec_of(source)?, &standalone(deadline))
            .await
            .map_err(ot_engine_audio::stage::engine_error)?;
        Ok(fetched.source())
    }

    /// Opens one part of a stitch: a file under the scratch root, checked as a job's scratch
    /// source is, with the path the concat child reads it by.
    ///
    /// # Errors
    ///
    /// `INVALID_ARGUMENT` for a source that is not a scratch file, or one the fetch stage
    /// refuses (outside the root, a symlink, missing).
    pub(crate) async fn open_scratch_part(
        &self,
        source: &pb::Source,
        deadline: Duration,
    ) -> Result<(Arc<dyn MediaSource>, std::path::PathBuf), EngineError> {
        let Some(pb::source::Location::ScratchPath(path)) = &source.location else {
            return Err(EngineError::InvalidArgument(UserMessage(
                "a stitch part must be a scratch_path".into(),
            )));
        };
        let opened = self.open(source, deadline).await?;
        let path = std::path::Path::new(path);
        let full = if path.is_absolute() {
            path.to_owned()
        } else {
            self.scratch_root.join(path)
        };
        Ok((opened, full))
    }

    /// The stored waveform peaks of one audio stream (keyed `small`, `medium`, `large`) and the
    /// audio's duration in seconds: the recording goes through the same fetch and decode as a
    /// job's, and the spool is dropped when the peaks are read.
    ///
    /// # Errors
    ///
    /// The fetch and decode stages' errors.
    pub(crate) async fn waveform(
        &self,
        source: &pb::Source,
        audio_stream_index: u32,
        deadline: Duration,
    ) -> Result<
        (
            std::collections::BTreeMap<String, pb::WaveformResolution>,
            f64,
        ),
        EngineError,
    > {
        let handle = standalone(deadline);
        let fetched = self
            .stages
            .fetch(&spec_of(source)?, &handle)
            .await
            .map_err(ot_engine_audio::stage::engine_error)?;
        let params = DecodeParams {
            audio_stream_index,
            declared_duration: None,
            spool_format: PcmFormat::S16,
        };
        let decoded = self
            .stages
            .decode(fetched, params, &handle)
            .await
            .map_err(ot_engine_audio::stage::engine_error)?;
        Ok((waveforms(&decoded), decoded.facts.audio_s))
    }

    /// The child's limits for one `MediaService` RPC: the CPU limit of an unknown duration, the
    /// configured address space, and the request's deadline as wall clock.
    #[must_use]
    pub(crate) fn limits(&self, deadline: Duration) -> Limits {
        Limits {
            cpu_seconds: self.child_limits.0,
            address_space_mib: self.child_limits.1,
            wall_clock: deadline,
            nice: 0,
        }
    }

    /// The configured ffmpeg, checked once against the pin.
    ///
    /// # Errors
    ///
    /// `FAILED_PRECONDITION` naming why the binary is refused.
    pub(crate) async fn ensure_verified(&self) -> Result<&Verified, EngineError> {
        self.verified
            .get_or_init(|| verify(&self.runner))
            .await
            .as_ref()
            .map_err(|e| {
                EngineError::FailedPrecondition(format!("media decoding is unavailable: {e}"))
            })
    }
}

/// A job handle for an RPC that is not a job: no cancellation but the deadline.
fn standalone(deadline: Duration) -> JobHandle {
    JobHandle {
        cancel: tokio_util::sync::CancellationToken::new(),
        deadline: tokio::time::Instant::now() + deadline,
        progress: Box::new(|_| {}),
        correct_duration: Box::new(|_| {}),
    }
}

/// `Source` to the audio crate's `SourceSpec`.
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

/// The three stored waveforms keyed `small`, `medium`, `large`, as a job's result carries them.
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
        ask: IngestAsk,
    ) -> BoxFuture<'a, Result<Ingested, EngineError>> {
        Box::pin(async move {
            let input = FetchInput {
                spec: spec_of(source)?,
                params: DecodeParams {
                    audio_stream_index: ask.audio_stream_index.unwrap_or(0),
                    declared_duration: None,
                    spool_format: PcmFormat::F32,
                },
            };
            self.ensure_verified().await?;
            let mut fetched = self.fetch.run(ctx, input).await?;
            if let Some(tap) = ask.tap {
                fetched.fetched = fetched
                    .fetched
                    .with_tap(Box::new(move |reader| tap(Arc::new(reader))));
            }
            let decoded = self.decode.run(ctx, fetched).await?;
            let map = decoded
                .spool
                .map_f32()
                .map_err(|e| EngineError::Internal(format!("cannot map the spool: {e}")))?;
            let waveform = if ask.want_waveform {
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
