//! The `Media` service over the shared media child: `Probe`, `Thumbnail`, `Render`, `Redact`.
//!
//! Each RPC checks `required_features`, waits for the ffmpeg check, opens the source the way a
//! job does (scratch path or presigned URL, through the URL fence), and runs one recipe in the
//! sandboxed child. Failures map like a decode's (`ot_engine_audio::stage::engine_error`): a
//! broken file is `INVALID_ARGUMENT` with the v0.7.0 sentence.

use std::sync::Arc;

use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::args::{RenditionSpec, ThumbnailSpec};
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media;
use ot_engine_audio::ingest::IngestError;
use ot_engine_audio::stage::engine_error;
use ot_engine_core::{EngineError, Readiness};
use ot_engine_proto::v1 as pb;
use tonic::{Request, Response, Status};

mod redact;

use super::file_stream::{FileStream, file_stream};
use super::status::to_status;
use crate::ingest::audio::AudioIngest;
use crate::ingest::invalid;
use crate::state::Features;

/// Largest rendition, bytes (a 24-hour recording at 320 kb/s).
const MAX_RENDITION_BYTES: u64 = 4 << 30;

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

type RenditionStream = FileStream<pb::RenderResponse>;
type RedactStream = FileStream<pb::RedactResponse>;

#[tonic::async_trait]
impl pb::media_service_server::MediaService for MediaGrpc {
    type RedactStream = RedactStream;
    type RenderStream = RenditionStream;

    async fn redact(
        &self,
        request: Request<pb::RedactRequest>,
    ) -> Result<Response<Self::RedactStream>, Status> {
        Ok(Response::new(self.redact_copy(request.into_inner()).await?))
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
        Ok(Response::new(pb::ProbeResponse {
            format_name: info.format_name,
            major_brand: info.major_brand,
            duration_s: info.duration_s,
            streams: info
                .streams
                .into_iter()
                .map(|s| pb::MediaStream {
                    kind: stream_kind(s.kind).into(),
                    codec: s.codec,
                    sample_rate: s.sample_rate,
                    channels: s.channels,
                })
                .collect(),
        }))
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
        if r.bitrate_kbps == 0 || r.bitrate_kbps > 512 {
            return Err(self.status(&invalid("bitrate_kbps must be 1..=512")));
        }
        let (source, limits) = self
            .prepare(&r.required_features, r.source.as_ref(), r.deadline_s)
            .await?;
        let track = r.audio_stream_index.unwrap_or(0);
        // The probe decides what v0.7.0 decided from ffprobe: stereo above two channels, 48 kHz
        // above 48 kHz.
        let info = media::probe(self.ingest.runner(), Arc::clone(&source), limits)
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
        let path = media::render(self.ingest.runner(), source, &spec, limits)
            .await
            .map_err(|e| self.decode_status(e))?;
        Ok(Response::new(file_stream(
            path,
            self.chunk_bytes,
            "rendition",
        )))
    }
}
