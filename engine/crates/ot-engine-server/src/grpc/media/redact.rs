//! `MediaService.Redact`: validates the request, then runs the redacting copy and streams the file.

use std::sync::Arc;

use ot_engine_audio::errors::DecodeError;
use ot_engine_audio::ffmpeg::log::StreamKind;
use ot_engine_audio::ffmpeg::media;
use ot_engine_audio::ffmpeg::redact::{RedactSpec, RedactStyle, redact};
use ot_engine_proto::v1 as pb;
use tonic::Status;

use super::MediaGrpc;
use crate::grpc::file_stream::{FileStream, file_stream};
use crate::ingest::invalid;

/// Largest redacted copy, bytes (the playback rendition's cap; a copied video is bounded by it
/// too).
const MAX_REDACTED_BYTES: u64 = 64 << 30;
/// Most intervals one request may carry.
const MAX_INTERVALS: usize = 100_000;
/// Longest ramp, milliseconds.
const MAX_FADE_MS: u32 = 100;

fn style_of(raw: i32) -> Option<RedactStyle> {
    match pb::RedactStyle::try_from(raw) {
        Ok(pb::RedactStyle::Mute) => Some(RedactStyle::Mute),
        Ok(pb::RedactStyle::Tone) => Some(RedactStyle::Tone),
        _ => None,
    }
}

impl MediaGrpc {
    /// The redacting copy of `r.audio_stream_index`, as a stream of chunks.
    pub(super) async fn redact_copy(
        &self,
        r: pb::RedactRequest,
    ) -> Result<FileStream<pb::RedactResponse>, Status> {
        let style = style_of(r.style).ok_or_else(|| self.status(&invalid("style is required")))?;
        if r.fade_ms == 0 || r.fade_ms > MAX_FADE_MS {
            return Err(self.status(&invalid("fade_ms must be 1..=100")));
        }
        if r.bitrate_kbps == 0 || r.bitrate_kbps > 512 {
            return Err(self.status(&invalid("bitrate_kbps must be 1..=512")));
        }
        if r.intervals.is_empty() || r.intervals.len() > MAX_INTERVALS {
            return Err(self.status(&invalid("intervals must hold 1..=100000 entries")));
        }
        let intervals: Vec<(f64, f64)> = r.intervals.iter().map(|i| (i.start_s, i.end_s)).collect();
        if !intervals
            .iter()
            .all(|(s, e)| s.is_finite() && e.is_finite() && e > s)
        {
            return Err(self.status(&invalid("every interval needs finite times, start < end")));
        }
        let (source, limits) = self
            .prepare(&r.required_features, r.source.as_ref(), r.deadline_s)
            .await?;
        let track = r.audio_stream_index.unwrap_or(0);
        let info = media::probe(self.ingest.runner(), Arc::clone(&source), limits)
            .await
            .map_err(|e| self.decode_status(e))?;
        let audio = info
            .audio(track)
            .ok_or_else(|| self.decode_status(DecodeError::NoAudioStream))?;
        if r.copy_video && !info.streams.iter().any(|s| s.kind == StreamKind::Video) {
            return Err(self.status(&invalid("the media has no video stream to copy")));
        }
        let spec = RedactSpec {
            audio_stream: track,
            style,
            fade_ms: r.fade_ms,
            intervals,
            bitrate_kbps: r.bitrate_kbps,
            downmix_to_stereo: audio.channels.is_some_and(|c| c > 2),
            resample_to_48k: audio.sample_rate.is_some_and(|s| s > 48_000),
            copy_video: r.copy_video,
            max_bytes: MAX_REDACTED_BYTES,
        };
        let path = redact(self.ingest.runner(), source, &spec, limits)
            .await
            .map_err(|e| self.decode_status(e))?;
        Ok(file_stream(path, self.chunk_bytes, "redacted copy"))
    }
}
