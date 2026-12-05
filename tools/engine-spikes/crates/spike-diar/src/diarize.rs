//! Result schema and pure helpers of `spike-speakrs-diarize` (S1).
//!
//! The run's `data` payload is [`DiarizeData`]: per-file stage timings (single-file runs), the
//! per-group wall times (always; a group is `--batch-files` files handed to
//! `run_batch_stream`), the totals and the real-time factor. RTTMs, centroid JSONs and
//! `ot-parity-hyp/v1` files are written next to it for `score_diar_parity.py`.

use serde::Serialize;

/// Audio seconds processed per wall second (the "RTFx" of the speakrs README).
#[must_use]
pub fn real_time_factor(audio_s: f64, wall_s: f64) -> f64 {
    if wall_s > 0.0 { audio_s / wall_s } else { 0.0 }
}

/// Split `items` into consecutive groups of at most `size` (`size` 0 is treated as 1).
#[must_use]
pub fn groups<T>(items: &[T], size: usize) -> Vec<&[T]> {
    items.chunks(size.max(1)).collect()
}

/// Stage timings of one file run alone (`--batch-files 1`).
#[derive(Debug, Clone, Serialize)]
pub struct FileTiming {
    /// Corpus recording id.
    pub recording_id: String,
    /// Audio length.
    pub audio_s: f64,
    /// WAV decode.
    pub decode_s: f64,
    /// Segmentation and embedding together (they overlap on CUDA).
    pub inference_s: f64,
    /// Clustering and reconstruction.
    pub post_s: f64,
    /// Segmentation worker time, when built with `stage-timings`.
    pub segmentation_s: Option<f64>,
    /// Embedding wall time, when built with `stage-timings`.
    pub embedding_s: Option<f64>,
    /// Decode plus inference plus post.
    pub total_s: f64,
    /// Audio seconds per wall second for `inference_s + post_s` (decode excluded).
    pub rt_factor: f64,
    /// Speakers in the output.
    pub n_speakers: usize,
    /// Turns in the output.
    pub n_turns: usize,
}

/// Wall time of one group of files.
#[derive(Debug, Clone, Serialize)]
pub struct GroupTiming {
    /// Recording ids in the group.
    pub recording_ids: Vec<String>,
    /// Sum of the group's audio.
    pub audio_s: f64,
    /// Wall time including decode.
    pub wall_s: f64,
    /// `audio_s / wall_s`.
    pub rt_factor: f64,
}

/// The `data` payload of the S1 run record.
#[derive(Debug, Serialize)]
pub struct DiarizeData {
    /// Execution mode label.
    pub mode: String,
    /// Segmentation arithmetic label.
    pub segmentation_math: String,
    /// Embedding arithmetic label.
    pub embedding_math: String,
    /// Files per `run_batch_stream` call (1 = one `run` per file).
    pub batch_files: usize,
    /// Model load time.
    pub load_s: f64,
    /// `SPEAKRS_CUDA_TUNE_FILE` as seen by the run, when set.
    pub tune_file: Option<String>,
    /// Per-file stage timings (empty for `--batch-files` above 1).
    pub files: Vec<FileTiming>,
    /// Per-group wall times.
    pub groups: Vec<GroupTiming>,
    /// Sum of audio seconds.
    pub total_audio_s: f64,
    /// Sum of group wall times.
    pub total_wall_s: f64,
    /// `total_audio_s / total_wall_s`.
    pub total_rt_factor: f64,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rt_factor_is_audio_over_wall_and_zero_without_wall_time() {
        assert!((real_time_factor(3600.0, 2.0) - 1800.0).abs() < 1e-9);
        assert!(real_time_factor(10.0, 0.0).abs() < f64::EPSILON);
    }

    #[test]
    fn groups_keep_order_and_the_short_tail() {
        let items = [1, 2, 3, 4, 5];
        assert_eq!(groups(&items, 2), vec![&[1, 2][..], &[3, 4][..], &[5][..]]);
        assert_eq!(groups(&items, 0).len(), 5);
    }
}
