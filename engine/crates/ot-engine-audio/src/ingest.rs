//! Fetch and decode, the work of the two ingest stages, free of the engine core's job types.
//!
//! [`Ingest::fetch`] opens the source and learns its size; [`Ingest::decode`] runs a decode
//! session (the sandboxed child, or the WAV handoff for a canonical scratch file), feeds each
//! block to the spool and the waveform envelope, and reports the real duration back to
//! admission. The `Stage` implementations in `crate::stage` are thin adapters over these two
//! methods: they translate `JobCtx` into a [`JobHandle`] and the errors into `EngineError`.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use object_store::ObjectStore;
use ot_engine_core::AudioSeconds;
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

use crate::decoder::{DecodeLimits, DecodeRequest, DecodeSession, Decoder, StreamProbe};
use crate::errors::DecodeError;
use crate::metrics::DecodeMetrics;
use crate::source::{
    ByteCounter, FetchError, HttpTimeouts, MediaSource, ObjectRangeSource, PresignedUrlSource,
    ScratchFileSource,
};
use crate::spool::{PcmFormat, PcmSpool, SAMPLE_RATE, SpoolDir, SpoolReader};
use crate::ssrf::SsrfPolicy;
use crate::wav::WavHandoff;
use crate::waveform::{EnergyEnvelope, Waveform};

/// Where a recording comes from.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SourceSpec {
    /// A file under the scratch root (the Python workers' handoff).
    ScratchPath(PathBuf),
    /// A presigned URL.
    PresignedUrl(String),
    /// An object in the configured store.
    Object {
        /// Key within the bucket.
        key: String,
        /// Object version, when the bucket is versioned.
        version: Option<String>,
    },
}

/// Settings of the ingest stages.
#[derive(Clone)]
pub struct IngestConfig {
    /// `scratch.root`.
    pub scratch_root: PathBuf,
    /// `openai.upload_dir`: the engine's own uploads (the OpenAI-compatible transcription
    /// facade spools a request's file there). A scratch path under it is read from it, on the
    /// scratch root's rules; `None` reads only the scratch root.
    pub upload_root: Option<PathBuf>,
    /// The URL fence (`decode.allowed_hosts`).
    pub ssrf: Arc<SsrfPolicy>,
    /// Timeouts and retries of every HTTP call.
    pub http: HttpTimeouts,
    /// The store behind `SourceSpec::Object`, if one is configured.
    pub object_store: Option<Arc<dyn ObjectStore>>,
    /// `decode.min_rt_factor`.
    pub min_rt_factor: f64,
    /// Duration assumed for the CPU limit when none is declared (`admission.unknown_duration_s`).
    pub unknown_duration: AudioSeconds,
    /// `decode.address_space_mib`.
    pub address_space_mib: u32,
    /// Wall clock of one decode.
    pub wall_clock: Duration,
    /// Samples after which a decode is refused.
    pub max_samples: u64,
}

impl std::fmt::Debug for IngestConfig {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("IngestConfig")
            .field("scratch_root", &self.scratch_root)
            .field("upload_root", &self.upload_root)
            .field("min_rt_factor", &self.min_rt_factor)
            .field("address_space_mib", &self.address_space_mib)
            .field("wall_clock", &self.wall_clock)
            .field("max_samples", &self.max_samples)
            .finish_non_exhaustive()
    }
}

/// What a stage tells ingest about its job: cancellation, the deadline, and two callbacks.
pub struct JobHandle {
    /// Fired when the job is cancelled.
    pub cancel: CancellationToken,
    /// The job's hard stop.
    pub deadline: Instant,
    /// `ProgressTx::report(Decode, fraction)`.
    pub progress: Box<dyn Fn(f32) + Send + Sync>,
    /// `JobCtx::correct_duration`.
    pub correct_duration: Box<dyn Fn(AudioSeconds) + Send + Sync>,
}

impl std::fmt::Debug for JobHandle {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("JobHandle")
            .field("deadline", &self.deadline)
            .finish_non_exhaustive()
    }
}

/// A failure of fetch or decode.
#[derive(Debug, thiserror::Error)]
pub enum IngestError {
    /// The decode failed.
    #[error(transparent)]
    Decode(#[from] DecodeError),
    /// The job's deadline passed.
    #[error("deadline exceeded")]
    Deadline,
}

/// What a decode calls, once, with a reader of the spool the moment it creates it: a consumer
/// that follows the writer starts before the decode ends. Called from the decode's async task, so
/// it must not block.
pub(crate) type SpoolTap = Box<dyn FnOnce(SpoolReader) + Send + Sync>;

/// An opened source.
pub struct Fetched {
    source: Arc<dyn MediaSource>,
    scratch: Option<Arc<ScratchFileSource>>,
    bytes: Arc<ByteCounter>,
    size: u64,
    started: Instant,
    tap: Option<SpoolTap>,
}

impl std::fmt::Debug for Fetched {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Fetched")
            .field("size", &self.size)
            .finish_non_exhaustive()
    }
}

impl Fetched {
    /// Size of the object in bytes.
    pub fn size(&self) -> u64 {
        self.size
    }

    /// The opened source, for a reader other than the decode stage (the `MediaService` RPCs).
    pub fn source(&self) -> Arc<dyn MediaSource> {
        Arc::clone(&self.source)
    }

    /// The decode of this source hands `tap` a reader of its spool as soon as the spool exists.
    #[must_use]
    pub fn with_tap(mut self, tap: SpoolTap) -> Self {
        self.tap = Some(tap);
        self
    }

    /// Seconds spent opening the source.
    pub(crate) fn elapsed(&self) -> Duration {
        self.started.elapsed()
    }
}

/// What the job plan asks of the decode.
#[derive(Debug, Clone, Copy)]
pub struct DecodeParams {
    /// Audio stream to decode.
    pub audio_stream_index: u32,
    /// Duration the caller declared.
    pub declared_duration: Option<AudioSeconds>,
    /// Spool format the plan chose.
    pub spool_format: PcmFormat,
}

/// What a decode measured, for `StageTimings.decode` and the metrics.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DecodeFacts {
    /// Seconds from the start of the fetch to the first block in the spool.
    pub first_audio_s: f64,
    /// Source bytes read.
    pub bytes_read: u64,
    /// Size of the source object.
    pub object_bytes: u64,
    /// Seconds of audio decoded.
    pub audio_s: f64,
    /// Wall seconds of the decode.
    pub wall_s: f64,
}

/// A decoded recording: PCM once on the host, plus what was learned on the way.
pub struct Decoded {
    /// The host PCM store.
    pub spool: PcmSpool,
    /// The three stored waveforms.
    pub waveforms: Vec<Waveform>,
    /// What the decoder found.
    pub probe: StreamProbe,
    /// Measurements.
    pub facts: DecodeFacts,
    // Keeps `ot_engine_host_pcm_bytes` honest for as long as the recording is held.
    _gauge: HostPcmGauge,
}

impl std::fmt::Debug for Decoded {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Decoded").finish_non_exhaustive()
    }
}

struct HostPcmGauge {
    metrics: Arc<dyn DecodeMetrics>,
    format: PcmFormat,
    bytes: i64,
}

impl Drop for HostPcmGauge {
    fn drop(&mut self) {
        self.metrics.host_pcm_bytes(self.format, -self.bytes);
    }
}

/// The ingest stages' shared machinery.
pub struct Ingest {
    cfg: IngestConfig,
    decoder: Arc<dyn Decoder>,
    spool: SpoolDir,
    metrics: Arc<dyn DecodeMetrics>,
}

impl std::fmt::Debug for Ingest {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Ingest")
            .field("cfg", &self.cfg)
            .finish_non_exhaustive()
    }
}

impl Ingest {
    /// Ingest over `decoder`, writing spools into `spool`.
    pub fn new(
        cfg: IngestConfig,
        decoder: Arc<dyn Decoder>,
        spool: SpoolDir,
        metrics: Arc<dyn DecodeMetrics>,
    ) -> Self {
        Self {
            cfg,
            decoder,
            spool,
            metrics,
        }
    }

    /// Opens the source. Every network call inside has its own timeout; the job's cancellation
    /// and deadline cut the wait short.
    ///
    /// # Errors
    /// [`IngestError`]; a missing or forbidden source is `InvalidMedia`-class, a transport
    /// failure is `Source`-class.
    pub async fn fetch(&self, spec: &SourceSpec, job: &JobHandle) -> Result<Fetched, IngestError> {
        let started = Instant::now();
        let bytes = Arc::new(ByteCounter::default());
        let open = self.open(spec, Arc::clone(&bytes));
        let (source, scratch) = race(job, open).await??;
        let size = source.len().ok_or_else(|| {
            DecodeError::Source(FetchError::Transport("the source has no known size".into()))
        })?;
        Ok(Fetched {
            source,
            scratch,
            bytes,
            size,
            started,
            tap: None,
        })
    }

    async fn open(
        &self,
        spec: &SourceSpec,
        bytes: Arc<ByteCounter>,
    ) -> Result<(Arc<dyn MediaSource>, Option<Arc<ScratchFileSource>>), DecodeError> {
        match spec {
            SourceSpec::ScratchPath(path) => {
                let root = match &self.cfg.upload_root {
                    Some(uploads) if path.starts_with(uploads) => uploads,
                    _ => &self.cfg.scratch_root,
                };
                let file = Arc::new(ScratchFileSource::open(root, Path::new(path), bytes)?);
                Ok((Arc::clone(&file) as Arc<dyn MediaSource>, Some(file)))
            }
            SourceSpec::PresignedUrl(url) => {
                let source =
                    PresignedUrlSource::open(url, Arc::clone(&self.cfg.ssrf), self.cfg.http, bytes)
                        .await?;
                Ok((Arc::new(source), None))
            }
            SourceSpec::Object { key, version } => {
                let store =
                    self.cfg.object_store.clone().ok_or_else(|| {
                        FetchError::Transport("no object store is configured".into())
                    })?;
                let source = ObjectRangeSource::open(store, key, version.clone(), bytes).await?;
                Ok((Arc::new(source), None))
            }
        }
    }

    /// Decodes the recording into a spool.
    ///
    /// # Errors
    /// [`IngestError`]. Dropping the future (or cancelling the job) ends the child.
    pub async fn decode(
        &self,
        mut fetched: Fetched,
        params: DecodeParams,
        job: &JobHandle,
    ) -> Result<Decoded, IngestError> {
        let decode_started = Instant::now();
        let mut session = self.start(&fetched, params)?;
        let probe = race(job, &mut session.probe)
            .await?
            // The decode task always answers the probe; a dropped sender means it died.
            .map_err(|_| DecodeError::Interrupted)??;
        if let Some(duration) = probe.duration {
            (job.correct_duration)(duration);
        }
        let mut writer = self
            .spool
            .writer(params.spool_format)
            .map_err(DecodeError::from)?;
        if let Some(tap) = fetched.tap.take() {
            tap(writer.reader());
        }
        let mut envelope = EnergyEnvelope::new();
        let mut first_audio_s = None;
        // A pipe often hides the container's duration; the caller's declaration stands in.
        let expected = probe
            .duration
            .or(params.declared_duration)
            .map(|d| d.0 * f64::from(SAMPLE_RATE));
        while let Some(item) = race(job, session.blocks.recv()).await? {
            let block = item?;
            writer
                .append(&block.samples)
                .await
                .map_err(DecodeError::from)?;
            envelope.push(&block.samples);
            if first_audio_s.is_none() {
                let elapsed = fetched.started.elapsed();
                first_audio_s = Some(elapsed.as_secs_f64());
                self.metrics.first_audio(probe.container, elapsed);
            }
            if let Some(total) = expected.filter(|t| *t > 0.0) {
                #[expect(
                    clippy::cast_possible_truncation,
                    clippy::cast_precision_loss,
                    reason = "a progress fraction"
                )]
                (job.progress)((writer.len_samples() as f64 / total) as f32);
            }
        }
        let spool = writer.finish();
        let waveforms = envelope.finish().ok_or(DecodeError::ZeroDuration)?;
        let duration = spool.duration();
        (job.correct_duration)(duration);
        let facts = DecodeFacts {
            first_audio_s: first_audio_s.unwrap_or_default(),
            bytes_read: fetched.bytes.total(),
            object_bytes: fetched.size,
            audio_s: duration.0,
            wall_s: decode_started.elapsed().as_secs_f64(),
        };
        self.metrics.decoded(
            Duration::from_secs_f64(facts.audio_s),
            Duration::from_secs_f64(facts.wall_s),
        );
        self.metrics.bytes(facts.bytes_read, facts.object_bytes);
        let pcm_bytes = i64::try_from(spool.len_samples() * params.spool_format.bytes_per_sample())
            .unwrap_or(i64::MAX);
        self.metrics.host_pcm_bytes(params.spool_format, pcm_bytes);
        let gauge = HostPcmGauge {
            metrics: Arc::clone(&self.metrics),
            format: params.spool_format,
            bytes: pcm_bytes,
        };
        Ok(Decoded {
            spool,
            waveforms,
            probe,
            facts,
            _gauge: gauge,
        })
    }

    fn start(&self, fetched: &Fetched, params: DecodeParams) -> Result<DecodeSession, DecodeError> {
        let request = DecodeRequest {
            audio_stream_index: params.audio_stream_index,
            declared_duration: params.declared_duration,
            limits: DecodeLimits {
                cpu_seconds: DecodeLimits::cpu_seconds_for(
                    params.declared_duration,
                    self.cfg.unknown_duration,
                    self.cfg.min_rt_factor,
                ),
                address_space_mib: self.cfg.address_space_mib,
                wall_clock: self.cfg.wall_clock,
                max_samples: self.cfg.max_samples,
            },
            spool_format: params.spool_format,
        };
        // A canonical WAV from the scratch root needs no child; anything else, including a WAV
        // in another format or one hound cannot parse, goes to the decoder, which judges it.
        if params.audio_stream_index == 0
            && let Some(scratch) = &fetched.scratch
        {
            let file = scratch
                .file()
                .try_clone()
                .map_err(|e| FetchError::Transport(e.to_string()))?;
            if let Ok(Some(handoff)) = WavHandoff::open(file) {
                return handoff.start(&request);
            }
        }
        self.decoder.start(request, Arc::clone(&fetched.source))
    }
}

/// Awaits `work`, cut short by the job's cancellation and deadline.
async fn race<T>(job: &JobHandle, work: impl Future<Output = T>) -> Result<T, IngestError> {
    tokio::select! {
        biased;
        () = job.cancel.cancelled() => Err(DecodeError::Cancelled.into()),
        () = tokio::time::sleep_until(job.deadline) => Err(IngestError::Deadline),
        out = work => Ok(out),
    }
}
