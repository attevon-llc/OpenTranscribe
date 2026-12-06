//! The decode metrics written into the engine core's registry.

use std::time::Duration;

use ot_engine_core::metrics::{
    ContainerLabel, ContainerLabels, DecodeFailure, DecodeFailureLabels, EngineMetrics,
    FormatLabels, PcmFormatLabel,
};

use crate::decoder::ContainerKind;
use crate::metrics::{DecodeMetrics, FailureReason};
use crate::spool::PcmFormat;

impl DecodeMetrics for EngineMetrics {
    fn failure(&self, reason: FailureReason) {
        let reason = match reason {
            FailureReason::Exit => DecodeFailure::Exit,
            FailureReason::CpuLimit => DecodeFailure::CpuLimit,
            FailureReason::MemoryLimit => DecodeFailure::MemoryLimit,
            FailureReason::Seccomp => DecodeFailure::Seccomp,
            FailureReason::Timeout => DecodeFailure::Timeout,
            FailureReason::Protocol => DecodeFailure::Protocol,
        };
        self.decode_failures
            .get_or_create(&DecodeFailureLabels { reason })
            .inc();
    }

    fn first_audio(&self, container: ContainerKind, elapsed: Duration) {
        let container = match container {
            ContainerKind::Wav => ContainerLabel::Wav,
            ContainerKind::Mp3 => ContainerLabel::Mp3,
            ContainerKind::Mp4 => ContainerLabel::Mp4,
            ContainerKind::Matroska => ContainerLabel::Matroska,
            ContainerKind::Ogg => ContainerLabel::Ogg,
            ContainerKind::Flac => ContainerLabel::Flac,
            ContainerKind::Aac | ContainerKind::Other => ContainerLabel::Other,
        };
        self.decode_first_audio_seconds
            .get_or_create(&ContainerLabels { container })
            .observe(elapsed.as_secs_f64());
    }

    fn decoded(&self, audio: Duration, wall: Duration) {
        self.decode_audio_seconds.inc_by(audio.as_secs_f64());
        self.decode_wall_seconds.inc_by(wall.as_secs_f64());
    }

    fn bytes(&self, read: u64, object: u64) {
        self.decode_read_bytes.inc_by(read);
        self.decode_object_bytes.inc_by(object);
    }

    fn host_pcm_bytes(&self, format: PcmFormat, delta: i64) {
        let format = match format {
            PcmFormat::S16 => PcmFormatLabel::S16,
            PcmFormat::F32 => PcmFormatLabel::F32,
        };
        self.host_pcm_bytes
            .get_or_create(&FormatLabels { format })
            .inc_by(delta);
    }

    fn unreaped_children(&self, delta: i64) {
        self.decode_unreaped_children.inc_by(delta);
    }
}
