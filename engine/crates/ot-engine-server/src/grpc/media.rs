//! The `MediaService` over the shared media child: `Probe`, `Thumbnail`, `Render`, `Stitch`,
//! `Waveform`, `Redact` and `Align`.
//!
//! Each RPC checks `required_features`, waits for the ffmpeg check, opens the source the way a
//! job does (scratch path or presigned URL, through the URL fence), and runs one recipe in the
//! sandboxed child. Failures map like a decode's (`ot_engine_audio::stage::engine_error`): a
//! broken file is `INVALID_ARGUMENT` with the v0.7.0 sentence. `Align` decodes only its span and
//! re-times the text with the alignment model the jobs share (`crate::align_span`); a language
//! with no model is `FAILED_PRECONDITION` / `MODEL_NOT_SERVED`.

use std::sync::Arc;

use futures_util::StreamExt as _;
use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::args::{
    RenditionSpec, SpanSpec, StitchSpec, SubtitleMuxSpec, SubtitleTarget, ThumbnailSpec,
};
use ot_engine_audio::ffmpeg::ffprobe::StreamInfo;
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media;
use ot_engine_audio::ffmpeg::runner::Limits;
use ot_engine_audio::ingest::IngestError;
use ot_engine_audio::source::MediaSource;
use ot_engine_audio::stage::engine_error;
use ot_engine_core::{
    Admission, AudioSeconds, EngineError, FairnessKey, JobId, JobSpec, Readiness,
};
use ot_engine_proto::v1 as pb;
use tonic::{Request, Response, Status};

mod redact;

use super::convert::class;
use super::file_stream::{FileStream, file_stream};
use super::status::{status_with_reason, to_status};
use crate::align::Alignment;
use crate::align_span::{self, align_span};
use crate::ingest::audio::AudioIngest;
use crate::ingest::invalid;
use crate::media::{ALIGN_FEATURE, FEATURES};
use crate::state::Features;

/// Largest rendition or WAV, bytes (a 24-hour recording at 320 kb/s; 16 kHz mono s16 is 2.8 GB
/// a day).
const MAX_RENDITION_BYTES: u64 = 4 << 30;
/// Hard stop of one `Align` call, from its start: a span is seconds, so this is generous.
const ALIGN_DEADLINE: std::time::Duration = std::time::Duration::from_secs(120);
/// What admission charges at least, seconds of audio.
const MIN_CHARGE_S: f64 = 0.1;

/// What the service is made of.
pub(crate) struct Parts {
    /// The shared media child.
    pub ingest: Arc<AudioIngest>,
    /// The alignment models the jobs loaded; `Align` shares them, it loads none.
    pub alignment: Arc<Alignment>,
    /// The admission controller `Align` is admitted by.
    pub admission: Admission,
    /// Readiness, for the reason of an `UNAVAILABLE`.
    pub readiness: Readiness,
}

impl std::fmt::Debug for Parts {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Parts")
            .field("readiness", &self.readiness)
            .finish_non_exhaustive()
    }
}

/// Largest audio export, bytes (an `original` copy of a long recording, or its WAV).
const MAX_EXPORT_BYTES: u64 = 16 << 30;

/// Largest SRT text of a subtitle mux, bytes.
const MAX_SUBTITLE_BYTES: usize = 16 << 20;

/// Largest stitched file, bytes.
const MAX_STITCH_BYTES: u64 = 64 << 30;

/// Parts of one stitch.
const MAX_STITCH_PARTS: usize = 256;

/// The service.
pub(crate) struct MediaGrpc {
    ingest: Arc<AudioIngest>,
    alignment: Arc<Alignment>,
    admission: Admission,
    readiness: Readiness,
    features: Features,
    chunk_bytes: usize,
}

impl std::fmt::Debug for MediaGrpc {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("MediaGrpc")
            .field("readiness", &self.readiness)
            .field("features", &self.features)
            .field("chunk_bytes", &self.chunk_bytes)
            .finish_non_exhaustive()
    }
}

/// The tonic server, with message sizes set from `server.max_message_bytes`.
#[must_use]
pub(crate) fn service(
    parts: Parts,
    max_message_bytes: usize,
    chunk_bytes: usize,
) -> pb::media_service_server::MediaServiceServer<MediaGrpc> {
    // The served names are contract features, so this cannot fail; an empty set would refuse
    // every request that lists a feature, the safe direction.
    let served = FEATURES
        .into_iter()
        .chain((!parts.alignment.is_empty()).then_some(ALIGN_FEATURE));
    let features = Features::new(served).unwrap_or_default();
    pb::media_service_server::MediaServiceServer::new(MediaGrpc {
        ingest: parts.ingest,
        alignment: parts.alignment,
        admission: parts.admission,
        readiness: parts.readiness,
        features,
        chunk_bytes: chunk_bytes.max(1),
    })
    .max_decoding_message_size(max_message_bytes)
    .max_encoding_message_size(max_message_bytes)
}

impl MediaGrpc {
    fn status(&self, e: &EngineError) -> Status {
        to_status(e, &self.readiness.state())
    }

    fn decode_status(&self, e: DecodeError) -> Status {
        self.status(&engine_error(IngestError::Decode(e)))
    }

    /// Checks features and ffmpeg, opens the source, and returns it with the child's limits.
    async fn prepare(
        &self,
        required: &[String],
        source: Option<&pb::Source>,
        deadline_s: u32,
    ) -> Result<(Arc<dyn MediaSource>, Limits), Status> {
        self.features.require(required)?;
        self.open(source, crate::grpc::convert::deadline(deadline_s))
            .await
    }

    /// Waits for the ffmpeg check and opens the source.
    async fn open(
        &self,
        source: Option<&pb::Source>,
        deadline: std::time::Duration,
    ) -> Result<(Arc<dyn MediaSource>, Limits), Status> {
        self.ingest
            .ensure_verified()
            .await
            .map_err(|e| self.status(&e))?;
        let source = source.ok_or_else(|| self.status(&invalid("source is required")))?;
        let opened = self
            .ingest
            .open(source, deadline)
            .await
            .map_err(|e| self.status(&e))?;
        Ok((opened, self.ingest.limits(deadline)))
    }

    /// `Align`: the words of one span, re-timed.
    async fn align_words(&self, r: pb::AlignRequest) -> Result<pb::AlignResponse, Status> {
        self.features.require(&r.required_features)?;
        let span = align_span::check(r.span.as_ref(), &r.text).map_err(|e| self.status(&e))?;
        let language = r.language.to_ascii_lowercase();
        let served = self.alignment.get(&language).ok_or_else(|| {
            status_with_reason(
                tonic::Code::FailedPrecondition,
                &format!("no alignment model is served for language {language:?}"),
                pb::ErrorReason::ModelNotServed,
                None,
            )
        })?;
        let spec = JobSpec {
            id: JobId(uuid::Uuid::new_v4()),
            file_ref: uuid::Uuid::nil(),
            class: class(r.priority()).map_err(|e| self.status(&e))?,
            fairness: FairnessKey::from_wire(&r.fairness_key)
                .ok_or_else(|| self.status(&invalid("fairness_key must be empty or 16 bytes")))?,
            declared_duration: Some(AudioSeconds((span.end_s - span.start_s).max(MIN_CHARGE_S))),
            deadline: ALIGN_DEADLINE,
            device_bytes: 0,
        };
        // The model's room on the card is checked before the span is decoded, as ASR's is.
        served.admit().map_err(|e| self.status(&e))?;
        let permit = self
            .admission
            .try_admit(&spec)
            .map_err(|e| self.status(&e.into()))?;
        let (source, limits) = self.open(r.source.as_ref(), ALIGN_DEADLINE).await?;
        let pcm = media::decode_span(
            self.ingest.runner(),
            source,
            &SpanSpec {
                audio_stream: r.audio_stream_index.unwrap_or(0),
                start_s: span.start_s,
                duration_s: span.end_s - span.start_s,
            },
            limits,
        )
        .await
        .map_err(|e| self.decode_status(e))?;
        // The model run cannot be interrupted once started: the budget is held until it ends,
        // even if the caller goes away.
        let hold = permit.defer_release();
        let word_timing = served.word_timing().to_owned();
        let words = tokio::task::spawn_blocking(move || {
            let _hold = hold;
            let held = served.acquire()?;
            align_span(held.aligner()?, &pcm, &span)
        })
        .await
        .map_err(|e| {
            self.status(&EngineError::Internal(format!(
                "the alignment task failed: {e}"
            )))
        })?
        .map_err(|e| self.status(&e))?;
        permit.mark_completed();
        Ok(pb::AlignResponse {
            words,
            provenance: Some(pb::Provenance {
                word_timing,
                ..pb::Provenance::default()
            }),
        })
    }
}

fn stream_kind(kind: StreamKind) -> pb::MediaStreamKind {
    match kind {
        StreamKind::Audio => pb::MediaStreamKind::Audio,
        StreamKind::Video => pb::MediaStreamKind::Video,
        StreamKind::Subtitle => pb::MediaStreamKind::Subtitle,
        StreamKind::Other => pb::MediaStreamKind::Unspecified,
    }
}

fn probe_stream(s: StreamInfo) -> pb::MediaStream {
    pb::MediaStream {
        kind: stream_kind(s.kind).into(),
        index: s.index,
        codec: s.codec,
        sample_rate: s.sample_rate,
        channels: s.channels,
        bits_per_sample: s.bits_per_sample,
        width: s.width,
        height: s.height,
        frame_rate: s.frame_rate,
        frame_count: s.frame_count,
        duration_s: s.duration_s,
        bit_rate: s.bit_rate,
        is_default: s.is_default,
        tags: s.tags.into_iter().collect(),
        pix_fmt: s.pix_fmt,
        profile: s.profile,
        level: s.level,
        is_attached_picture: s.is_attached_picture,
        display_aspect_ratio: s.display_aspect_ratio,
    }
}

fn probe_response(info: media::MediaInfo) -> pb::ProbeResponse {
    pb::ProbeResponse {
        major_brand: info.major_brand().map(str::to_owned),
        format_name: info.format_name,
        duration_s: info.duration_s,
        streams: info.streams.into_iter().map(probe_stream).collect(),
        format_long_name: info.format_long_name,
        bit_rate: info.bit_rate,
        tags: info.tags.into_iter().collect(),
    }
}

type RenditionStream = FileStream<pb::RenderResponse>;
type StitchStream = FileStream<pb::StitchResponse>;
type RedactStream = FileStream<pb::RedactResponse>;

/// The rendition's chunks; the last one also names the file an audio export chose.
fn rendition_stream<P>(
    path: P,
    chunk_bytes: usize,
    chosen: Option<(&'static str, &'static str)>,
) -> RenditionStream
where
    P: AsRef<std::path::Path> + Send + Sync + 'static,
{
    let chunks = file_stream(path, chunk_bytes, "rendition");
    let Some((extension, content_type)) = chosen else {
        return chunks;
    };
    Box::pin(chunks.map(move |item| {
        item.map(|mut chunk: pb::RenderResponse| {
            if chunk.last {
                extension.clone_into(&mut chunk.extension);
                content_type.clone_into(&mut chunk.content_type);
            }
            chunk
        })
    }))
}

#[tonic::async_trait]
impl pb::media_service_server::MediaService for MediaGrpc {
    type RedactStream = RedactStream;
    type RenderStream = RenditionStream;
    type StitchStream = StitchStream;

    async fn redact(
        &self,
        request: Request<pb::RedactRequest>,
    ) -> Result<Response<Self::RedactStream>, Status> {
        Ok(Response::new(self.redact_copy(request.into_inner()).await?))
    }

    async fn align(
        &self,
        request: Request<pb::AlignRequest>,
    ) -> Result<Response<pb::AlignResponse>, Status> {
        self.align_words(request.into_inner())
            .await
            .map(Response::new)
    }

    async fn probe(
        &self,
        request: Request<pb::ProbeRequest>,
    ) -> Result<Response<pb::ProbeResponse>, Status> {
        let r = request.into_inner();
        let (source, limits) = self
            .prepare(&r.required_features, r.source.as_ref(), r.deadline_s)
            .await?;
        let info = media::probe(self.ingest.runner(), source, limits)
            .await
            .map_err(|e| self.decode_status(e))?;
        Ok(Response::new(probe_response(info)))
    }

    async fn thumbnail(
        &self,
        request: Request<pb::ThumbnailRequest>,
    ) -> Result<Response<pb::ThumbnailResponse>, Status> {
        let r = request.into_inner();
        if !(r.seek_s.is_finite() && r.seek_s >= 0.0)
            || r.sample_fps == 0
            || r.candidate_frames == 0
            || r.max_dimension == 0
            || r.black_percent > 100
            || r.quality > 100
        {
            return Err(self.status(&invalid("thumbnail settings are out of range")));
        }
        let (source, limits) = self
            .prepare(&r.required_features, r.source.as_ref(), r.deadline_s)
            .await?;
        let spec = ThumbnailSpec {
            seek_s: r.seek_s,
            sample_fps: r.sample_fps,
            candidates: r.candidate_frames,
            black_percent: r.black_percent,
            max_dimension: r.max_dimension,
            quality: r.quality,
        };
        let image = media::thumbnail(self.ingest.runner(), source, &spec, limits)
            .await
            .map_err(|e| self.decode_status(e))?;
        Ok(Response::new(pb::ThumbnailResponse {
            webp: image.unwrap_or_default(),
        }))
    }

    async fn render(
        &self,
        request: Request<pb::RenderRequest>,
    ) -> Result<Response<Self::RenderStream>, Status> {
        let r = request.into_inner();
        let kind = r.kind();
        if kind == pb::RenderKind::Unspecified {
            return Err(self.status(&invalid("kind is required")));
        }
        if kind == pb::RenderKind::PlaybackAac && (r.bitrate_kbps == 0 || r.bitrate_kbps > 512) {
            return Err(self.status(&invalid("bitrate_kbps must be 1..=512")));
        }
        if kind == pb::RenderKind::AudioExport
            && r.audio_format() == pb::AudioExportFormat::Unspecified
        {
            return Err(self.status(&invalid("audio_format is required")));
        }
        if kind == pb::RenderKind::SubtitleMux
            && (r.subtitle_container() == pb::SubtitleContainer::Unspecified
                || r.subtitles.is_empty()
                || r.subtitles.len() > MAX_SUBTITLE_BYTES)
        {
            return Err(self.status(&invalid(
                "subtitle_container and 1 B to 16 MiB of subtitles are required",
            )));
        }
        let (source, limits) = self
            .prepare(&r.required_features, r.source.as_ref(), r.deadline_s)
            .await?;
        let track = r.audio_stream_index.unwrap_or(0);
        let runner = self.ingest.runner();
        let (path, chosen) = match kind {
            pb::RenderKind::Wav16kMono => (
                media::wav(runner, source, track, MAX_RENDITION_BYTES, limits).await,
                None,
            ),
            pb::RenderKind::AudioExport => {
                let format = match r.audio_format() {
                    pb::AudioExportFormat::Mp3 => media::ExportFormat::Mp3,
                    pb::AudioExportFormat::Wav => media::ExportFormat::Wav,
                    pb::AudioExportFormat::Flac => media::ExportFormat::Flac,
                    _ => media::ExportFormat::Original,
                };
                let asked = media::ExportRequest {
                    format,
                    audio_stream: track,
                    max_bytes: MAX_EXPORT_BYTES,
                };
                match media::audio_export(runner, source, asked, limits).await {
                    Ok(export) => (
                        Ok(export.path),
                        Some((export.extension, export.content_type)),
                    ),
                    Err(e) => (Err(e), None),
                }
            }
            pb::RenderKind::SubtitleMux => {
                let spec = SubtitleMuxSpec {
                    target: match r.subtitle_container() {
                        pb::SubtitleContainer::Mkv => SubtitleTarget::Mkv,
                        _ => SubtitleTarget::Mp4,
                    },
                    max_bytes: MAX_STITCH_BYTES,
                };
                (
                    media::subtitle_mux(runner, source, &r.subtitles, &spec, limits).await,
                    None,
                )
            }
            _ => {
                // The probe decides what v0.7.0 decided from ffprobe: stereo above two channels,
                // 48 kHz above 48 kHz.
                let info = media::probe(runner, Arc::clone(&source), limits)
                    .await
                    .map_err(|e| self.decode_status(e))?;
                let audio = info.audio(track);
                let spec = RenditionSpec {
                    audio_stream: track,
                    bitrate_kbps: r.bitrate_kbps,
                    downmix_to_stereo: audio.and_then(|a| a.channels).is_some_and(|c| c > 2),
                    resample_to_48k: audio
                        .and_then(|a| a.sample_rate)
                        .is_some_and(|s| s > 48_000),
                    max_bytes: MAX_RENDITION_BYTES,
                };
                (media::render(runner, source, &spec, limits).await, None)
            }
        };
        let path = path.map_err(|e| self.decode_status(e))?;
        Ok(Response::new(rendition_stream(
            path,
            self.chunk_bytes,
            chosen,
        )))
    }

    async fn stitch(
        &self,
        request: Request<pb::StitchRequest>,
    ) -> Result<Response<Self::StitchStream>, Status> {
        let r = request.into_inner();
        if r.parts.is_empty() || r.parts.len() > MAX_STITCH_PARTS {
            return Err(self.status(&invalid("parts must hold 1..=256 sources")));
        }
        self.features.require(&r.required_features)?;
        self.ingest
            .ensure_verified()
            .await
            .map_err(|e| self.status(&e))?;
        let deadline = crate::grpc::convert::deadline(r.deadline_s);
        let limits = self.ingest.limits(deadline);
        let mut paths = Vec::with_capacity(r.parts.len());
        let mut infos = Vec::with_capacity(r.parts.len());
        for part in &r.parts {
            let (source, path) = self
                .ingest
                .open_scratch_part(part, deadline)
                .await
                .map_err(|e| self.status(&e))?;
            infos.push(
                media::probe(self.ingest.runner(), source, limits)
                    .await
                    .map_err(|e| self.decode_status(e))?,
            );
            paths.push(path);
        }
        let spec = StitchSpec::new(&r.extension, media::can_copy(&infos), MAX_STITCH_BYTES)
            .ok_or_else(|| {
                self.status(&invalid(
                    "extension must be 1 to 8 lowercase letters or digits",
                ))
            })?;
        let path = media::stitch(self.ingest.runner(), &paths, &spec, limits)
            .await
            .map_err(|e| self.decode_status(e))?;
        Ok(Response::new(file_stream(
            path,
            self.chunk_bytes,
            "stitched file",
        )))
    }

    async fn waveform(
        &self,
        request: Request<pb::WaveformRequest>,
    ) -> Result<Response<pb::WaveformResponse>, Status> {
        let r = request.into_inner();
        self.features.require(&r.required_features)?;
        self.ingest
            .ensure_verified()
            .await
            .map_err(|e| self.status(&e))?;
        let source = r
            .source
            .as_ref()
            .ok_or_else(|| self.status(&invalid("source is required")))?;
        let deadline = crate::grpc::convert::deadline(r.deadline_s);
        let (waveform, audio_duration_s) = self
            .ingest
            .waveform(source, r.audio_stream_index.unwrap_or(0), deadline)
            .await
            .map_err(|e| self.status(&e))?;
        Ok(Response::new(pb::WaveformResponse {
            waveform: waveform.into_iter().collect(),
            audio_duration_s,
        }))
    }
}
