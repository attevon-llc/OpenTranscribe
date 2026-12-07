//! The `MediaService` over the shared media child: `Probe`, `Thumbnail`, `Render`, `Stitch`,
//! `Waveform`.
//!
//! Each RPC checks `required_features`, waits for the ffmpeg check, opens the source the way a
//! job does (scratch path or presigned URL, through the URL fence), and runs one recipe in the
//! sandboxed child. Failures map like a decode's (`ot_engine_audio::stage::engine_error`): a
//! broken file is `INVALID_ARGUMENT` with the v0.7.0 sentence. `Redact` is not served yet.

use std::pin::Pin;
use std::sync::Arc;

use futures_util::{Stream, StreamExt as _};
use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::args::{
    RenditionSpec, StitchSpec, SubtitleMuxSpec, SubtitleTarget, ThumbnailSpec,
};
use ot_engine_audio::ffmpeg::ffprobe::StreamInfo;
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media;
use ot_engine_audio::ingest::IngestError;
use ot_engine_audio::stage::engine_error;
use ot_engine_core::{EngineError, Readiness};
use ot_engine_proto::v1 as pb;
use sha2::{Digest as _, Sha256};
use tokio::io::AsyncReadExt as _;
use tonic::{Request, Response, Status};

use super::status::to_status;
use crate::ingest::audio::AudioIngest;
use crate::ingest::invalid;
use crate::state::Features;

/// Largest rendition or WAV, bytes (a 24-hour recording at 320 kb/s; 16 kHz mono s16 is 2.8 GB
/// a day).
const MAX_RENDITION_BYTES: u64 = 4 << 30;

/// Largest audio export, bytes (an `original` copy of a long recording, or its WAV).
const MAX_EXPORT_BYTES: u64 = 16 << 30;

/// Largest SRT text of a subtitle mux, bytes.
const MAX_SUBTITLE_BYTES: usize = 16 << 20;

/// Largest stitched file, bytes.
const MAX_STITCH_BYTES: u64 = 64 << 30;

/// Parts of one stitch.
const MAX_STITCH_PARTS: usize = 256;

/// The service.
pub struct MediaGrpc {
    ingest: Arc<AudioIngest>,
    readiness: Readiness,
    features: Features,
    chunk_bytes: usize,
}

/// The tonic server, with message sizes set from `server.max_message_bytes`.
#[must_use]
pub fn service(
    ingest: Arc<AudioIngest>,
    readiness: Readiness,
    max_message_bytes: usize,
    chunk_bytes: usize,
) -> pb::media_service_server::MediaServiceServer<MediaGrpc> {
    // The served names are contract features, so this cannot fail; an empty set would refuse
    // every request that lists a feature, the safe direction.
    let features = Features::new(crate::media::FEATURES).unwrap_or_default();
    pb::media_service_server::MediaServiceServer::new(MediaGrpc {
        ingest,
        readiness,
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
    ) -> Result<
        (
            Arc<dyn ot_engine_audio::source::MediaSource>,
            ot_engine_audio::ffmpeg::runner::Limits,
        ),
        Status,
    > {
        self.features.require(required)?;
        self.ingest
            .ensure_verified()
            .await
            .map_err(|e| self.status(&e))?;
        let source = source.ok_or_else(|| self.status(&invalid("source is required")))?;
        let deadline = crate::grpc::convert::deadline(deadline_s);
        let opened = self
            .ingest
            .open(source, deadline)
            .await
            .map_err(|e| self.status(&e))?;
        Ok((opened, self.ingest.limits(deadline)))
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

type RenditionStream = Pin<Box<dyn Stream<Item = Result<pb::RenderResponse, Status>> + Send>>;
type StitchStream = Pin<Box<dyn Stream<Item = Result<pb::StitchResponse, Status>> + Send>>;
type RedactStream = Pin<Box<dyn Stream<Item = Result<pb::RedactResponse, Status>> + Send>>;

/// Streams the rendition file in chunks; the last chunk carries its size and SHA-256. The file
/// is removed when the stream ends or is dropped.
fn rendition_stream<P>(
    path: P,
    chunk_bytes: usize,
    chosen: Option<(&'static str, &'static str)>,
) -> RenditionStream
where
    P: AsRef<std::path::Path> + Send + Sync + 'static,
{
    struct State<P> {
        path: P,
        file: Option<tokio::fs::File>,
        hasher: Sha256,
        total: u64,
        done: bool,
    }
    let state = State {
        path,
        file: None,
        hasher: Sha256::new(),
        total: 0,
        done: false,
    };
    Box::pin(futures_util::stream::unfold(
        state,
        move |mut s| async move {
            if s.done {
                return None;
            }
            if s.file.is_none() {
                match tokio::fs::File::open(&s.path).await {
                    Ok(f) => s.file = Some(f),
                    Err(e) => {
                        s.done = true;
                        return Some((Err(Status::internal(format!("rendition: {e}"))), s));
                    }
                }
            }
            let mut buf = vec![0u8; chunk_bytes];
            let read = match s.file.as_mut() {
                Some(f) => f.read(&mut buf).await,
                None => Ok(0),
            };
            match read {
                Ok(0) => {
                    s.done = true;
                    let hash = std::mem::take(&mut s.hasher).finalize();
                    let last = pb::RenderResponse {
                        data: Vec::new(),
                        last: true,
                        bytes: s.total,
                        sha256: hash.iter().map(|b| format!("{b:02x}")).collect(),
                        extension: chosen.map(|(e, _)| e.to_owned()).unwrap_or_default(),
                        content_type: chosen.map(|(_, t)| t.to_owned()).unwrap_or_default(),
                    };
                    Some((Ok(last), s))
                }
                Ok(n) => {
                    buf.truncate(n);
                    s.hasher.update(&buf);
                    s.total += n as u64;
                    let chunk = pb::RenderResponse {
                        data: buf,
                        ..pb::RenderResponse::default()
                    };
                    Some((Ok(chunk), s))
                }
                Err(e) => {
                    s.done = true;
                    Some((Err(Status::internal(format!("rendition: {e}"))), s))
                }
            }
        },
    ))
}

/// The same chunks, as `Stitch` answers them.
fn stitch_stream<P>(path: P, chunk_bytes: usize) -> StitchStream
where
    P: AsRef<std::path::Path> + Send + Sync + 'static,
{
    Box::pin(rendition_stream(path, chunk_bytes, None).map(|item| {
        item.map(|c| pb::StitchResponse {
            data: c.data,
            last: c.last,
            bytes: c.bytes,
            sha256: c.sha256,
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
        _request: Request<pb::RedactRequest>,
    ) -> Result<Response<Self::RedactStream>, Status> {
        Err(Status::unimplemented(
            "media.redact is not served by this engine",
        ))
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
        Ok(Response::new(stitch_stream(path, self.chunk_bytes)))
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
