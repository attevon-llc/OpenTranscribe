//! Which clips share a device pass, and what the pass is padded to: no device code, so every rule
//! here is tested on a CPU.
//!
//! A pass runs `class` clips padded to one `bucket` of samples. The clips are normalised on the
//! host first (the model's `zero_mean_unit_var_norm` is a statistic of the whole clip), then
//! padded with zeros; the device masks the padding (the group norm's and positional
//! convolution's per-item lengths, the attention's key lengths, the pooling's row counts), so a
//! clip's output does not depend on its bucket, its batch or its neighbours.
//!
//! The pass shapes are few on purpose: each one is a captured CUDA graph, planned once, and
//! `PASS_SAMPLES` bounds `class · bucket` so one scratch serves every shape.

use std::collections::BTreeMap;

use half::f16;

use crate::audio::{AudioDims, normalize};

/// Bucket lengths in seconds, as many as the model's clip limit allows. Short buckets keep the
/// padding of a 3 s alignment chunk small; the 20 s one is the Python service's centre crop
/// (`crate::audio::MAX_CLIP_SECONDS`).
pub(crate) const BUCKET_SECONDS: [usize; 9] = [1, 2, 3, 4, 6, 8, 12, 16, 20];

/// Clips per pass.
pub const CLASSES: [usize; 5] = [1, 2, 4, 8, 16];

/// Most samples (`class · bucket`) one pass holds: two clips of the longest bucket, so the
/// scratch is twice the one of a lone 20 s clip.
pub(crate) const PASS_SAMPLES: usize = 640_000;

/// The shape of one device pass.
pub(crate) type PassKey = crate::graph::PassKey;

/// One pass of a batch: its shape and the batch rows it carries, in batch order.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Pass {
    /// The pass shape: `class` clips of `bucket` samples.
    pub key: PassKey,
    /// The batch rows, `key.class` of them.
    pub rows: Vec<usize>,
}

/// The bucket lengths, in samples, of a model at `rate` Hz whose clips are at most
/// `max_samples` long: `BUCKET_SECONDS` below the limit, then the limit itself.
#[must_use]
pub fn buckets(rate: usize, max_samples: usize) -> Vec<usize> {
    let mut out: Vec<usize> = BUCKET_SECONDS
        .iter()
        .map(|s| s * rate)
        .take_while(|&b| b < max_samples)
        .collect();
    out.push(max_samples);
    out
}

/// The largest class a pass of `bucket` samples may have.
#[must_use]
pub(crate) fn max_class(bucket: usize) -> usize {
    CLASSES
        .iter()
        .copied()
        .filter(|&c| c * bucket.max(1) <= PASS_SAMPLES)
        .max()
        .unwrap_or(1)
}

/// Every pass shape a model with these `buckets` may run.
#[must_use]
pub fn keys(buckets: &[usize]) -> Vec<PassKey> {
    buckets
        .iter()
        .flat_map(|&bucket| {
            CLASSES
                .iter()
                .filter(move |&&class| class <= max_class(bucket))
                .map(move |&class| PassKey { class, bucket })
        })
        .collect()
}

/// The passes that run clips of `lengths` samples: each clip goes to the smallest bucket that
/// holds it, the clips of a bucket are cut into runs of the largest classes that fit (seven
/// clips are passes of 4, 2 and 1: no pass carries a dummy clip), buckets run shortest first and
/// a bucket's clips in batch order. `None` when a clip is longer than the largest bucket.
#[must_use]
pub(crate) fn passes(lengths: &[usize], buckets: &[usize]) -> Option<Vec<Pass>> {
    let mut by_bucket: BTreeMap<usize, Vec<usize>> = BTreeMap::new();
    for (row, &len) in lengths.iter().enumerate() {
        let bucket = buckets.iter().copied().find(|&b| b >= len)?;
        by_bucket.entry(bucket).or_default().push(row);
    }
    let mut out = Vec::new();
    for (bucket, rows) in by_bucket {
        let mut rest = &rows[..];
        while !rest.is_empty() {
            let class = CLASSES
                .iter()
                .copied()
                .filter(|&c| c <= rest.len().min(max_class(bucket)))
                .max()
                .unwrap_or(1);
            let (now, later) = rest.split_at(class);
            out.push(Pass {
                key: PassKey { class, bucket },
                rows: now.to_vec(),
            });
            rest = later;
        }
    }
    Some(out)
}

/// Every row count a product of the model can have in any pass shape, sorted: `class` times the
/// frames after each feature convolution and after the last (the encoder's rows). The set the
/// one algorithm of a product must be accepted at.
#[must_use]
pub(crate) fn product_rows(audio: &AudioDims, buckets: &[usize]) -> Vec<usize> {
    let mut rows = Vec::new();
    for key in keys(buckets) {
        let mut frames = wave_len(audio, key.bucket);
        for (i, layer) in audio.conv.iter().enumerate() {
            let kernel = if i == 0 {
                super::padded_kernel(layer.kernel)
            } else {
                layer.kernel
            };
            frames = if frames < kernel {
                0
            } else {
                (frames - kernel) / layer.stride + 1
            };
            rows.push(key.class * frames);
        }
    }
    rows.sort_unstable();
    rows.dedup();
    rows
}

/// A pass's inputs on the host: the padded FP16 waves and the valid frame counts.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Packed {
    /// `[class][bucket + tap padding]` FP16 bits, each clip normalised (when the model asks)
    /// and followed by zeros.
    pub wave: Vec<u16>,
    /// Valid frames of each clip after the first convolution (the group norm's lengths).
    pub conv_frames: Vec<u32>,
    /// Valid frames of each clip after the feature encoder (the positional convolution's,
    /// the attention's and the pooling's lengths).
    pub frames: Vec<u32>,
}

/// Samples of one padded wave: the bucket and the zero samples the first convolution's padded
/// taps reach (`super::padded_kernel`).
#[must_use]
pub(crate) fn wave_len(audio: &AudioDims, bucket: usize) -> usize {
    let first = audio.conv.first().map_or(0, |c| c.kernel);
    bucket + super::padded_kernel(first) - first
}

/// Packs `clips` for a pass of `key`.
///
/// # Panics
///
/// Never for clips the pass shape was planned for; a clip longer than the bucket is a planning
/// bug and is truncated by the slice bound.
#[must_use]
pub(crate) fn pack(audio: &AudioDims, key: PassKey, clips: &[&[f32]]) -> Packed {
    let stride = wave_len(audio, key.bucket);
    let first = audio
        .conv
        .first()
        .copied()
        .unwrap_or(crate::audio::ConvLayer {
            channels: 0,
            kernel: 1,
            stride: 1,
        });
    let mut wave = vec![0u16; key.class * stride];
    let mut conv_frames = Vec::with_capacity(key.class);
    let mut frames = Vec::with_capacity(key.class);
    for (slot, clip) in clips.iter().enumerate() {
        let scaled;
        let samples: &[f32] = if audio.normalize {
            scaled = normalize(clip);
            &scaled
        } else {
            clip
        };
        for (dst, v) in wave[slot * stride..][..stride].iter_mut().zip(samples) {
            *dst = f16::from_f32(*v).to_bits();
        }
        conv_frames.push(
            clip.len()
                .checked_sub(first.kernel)
                .map_or(0, |n| n / first.stride + 1) as u32,
        );
        frames.push(audio.frames(clip.len()) as u32);
    }
    conv_frames.resize(key.class, 0);
    frames.resize(key.class, 0);
    Packed {
        wave,
        conv_frames,
        frames,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::audio::ConvLayer;

    fn base() -> AudioDims {
        let layer = |channels, kernel, stride| ConvLayer {
            channels,
            kernel,
            stride,
        };
        AudioDims {
            conv: vec![
                layer(512, 10, 5),
                layer(512, 3, 2),
                layer(512, 3, 2),
                layer(512, 3, 2),
                layer(512, 3, 2),
                layer(512, 2, 2),
                layer(512, 2, 2),
            ],
            pos_conv_kernel: 128,
            pos_conv_groups: 16,
            sampling_rate: 16_000,
            normalize: true,
        }
    }

    fn rate_buckets() -> Vec<usize> {
        buckets(16_000, 320_000)
    }

    #[test]
    fn the_buckets_end_at_the_models_clip_limit() {
        let b = rate_buckets();
        assert_eq!(b.first(), Some(&16_000));
        assert_eq!(b.last(), Some(&320_000));
        assert_eq!(b.len(), 9);
        // a model that stops at 6 s keeps the buckets below it and then 6 s itself
        assert_eq!(
            buckets(16_000, 96_000),
            vec![16_000, 32_000, 48_000, 64_000, 96_000]
        );
    }

    #[test]
    fn every_class_fits_the_sample_budget() {
        for key in keys(&rate_buckets()) {
            assert!(key.class * key.bucket <= PASS_SAMPLES, "{key:?}");
        }
        assert_eq!(max_class(320_000), 2);
        assert_eq!(max_class(256_000), 2);
        assert_eq!(max_class(192_000), 2);
        assert_eq!(max_class(64_000), 8);
        assert_eq!(max_class(16_000), 16);
        // a bucket larger than the budget still runs one clip
        assert_eq!(max_class(PASS_SAMPLES + 1), 1);
    }

    #[test]
    fn a_clip_goes_to_the_smallest_bucket_that_holds_it() {
        let b = rate_buckets();
        let one = |len| passes(&[len], &b).map(|p| p[0].key.bucket);
        assert_eq!(one(1), Some(16_000));
        assert_eq!(one(16_000), Some(16_000));
        assert_eq!(one(16_001), Some(32_000));
        assert_eq!(one(48_000 + 1), Some(64_000));
        assert_eq!(one(320_000), Some(320_000));
        assert_eq!(one(320_001), None);
    }

    #[test]
    fn rows_are_cut_into_passes_that_carry_each_once_with_no_dummy_clip() {
        let b = rate_buckets();
        // ten clips of 2.5 s (bucket 3 s: at most 16 clips), seven of 7 s (bucket 8 s: at most
        // 8), one of 19 s (bucket 20 s)
        let mut lengths = vec![40_000; 10];
        lengths.extend(vec![112_000; 7]);
        lengths.push(304_000);
        let planned = passes(&lengths, &b).unwrap_or_default();
        let shapes: Vec<(usize, usize)> = planned
            .iter()
            .map(|p| (p.key.bucket, p.key.class))
            .collect();
        assert_eq!(
            shapes,
            vec![
                (48_000, 8),
                (48_000, 2),
                (128_000, 4),
                (128_000, 2),
                (128_000, 1),
                (320_000, 1)
            ]
        );
        let mut seen: Vec<usize> = planned.iter().flat_map(|p| p.rows.clone()).collect();
        seen.sort_unstable();
        assert_eq!(seen, (0..lengths.len()).collect::<Vec<_>>());
        assert!(planned.iter().all(|p| p.rows.len() == p.key.class));
        // a bucket's rows keep batch order
        assert_eq!(planned[0].rows, (0..8).collect::<Vec<_>>());
        assert!(passes(&[320_001], &b).is_none());
        assert_eq!(passes(&[], &b), Some(Vec::new()));
    }

    #[test]
    fn every_planned_shape_is_one_the_graphs_are_keyed_by() {
        let b = rate_buckets();
        let all = keys(&b);
        let lengths: Vec<usize> = (1..40).map(|i| 8_000 * i % 320_000 + 1).collect();
        for pass in passes(&lengths, &b).unwrap_or_default() {
            assert!(all.contains(&pass.key), "{:?}", pass.key);
        }
    }

    #[test]
    fn a_pack_normalises_each_clip_alone_and_pads_with_zeros() {
        let audio = base();
        let key = PassKey {
            class: 2,
            bucket: 16_000,
        };
        let long: Vec<f32> = (0..9_000)
            .map(|i| (i as f32 * 0.01).sin() * 0.4 + 0.2)
            .collect();
        let short: Vec<f32> = (0..4_000).map(|i| (i as f32 * 0.03).cos() * 0.1).collect();
        let packed = pack(&audio, key, &[&long, &short]);
        let stride = wave_len(&audio, 16_000);
        assert_eq!(stride, 16_000 + 6);
        assert_eq!(packed.wave.len(), 2 * stride);
        // each clip's samples are the clip normalised on its own, whatever its neighbour is
        for (slot, clip) in [&long, &short].into_iter().enumerate() {
            let alone = normalize(clip);
            let row = &packed.wave[slot * stride..][..stride];
            for (bits, v) in row.iter().zip(&alone) {
                assert_eq!(*bits, f16::from_f32(*v).to_bits());
            }
            assert!(row[clip.len()..].iter().all(|&b| b == 0));
        }
        assert_eq!(
            packed.frames,
            vec![audio.frames(9_000) as u32, audio.frames(4_000) as u32]
        );
        // the first convolution's frames of the clip, not of the padded wave
        assert_eq!(
            packed.conv_frames,
            vec![(9_000 - 10) / 5 + 1, (4_000 - 10) / 5 + 1]
        );
    }

    #[test]
    fn a_pack_without_normalisation_keeps_the_samples() {
        let mut audio = base();
        audio.normalize = false;
        let key = PassKey {
            class: 1,
            bucket: 16_000,
        };
        let clip = [0.5f32, -0.25, 1.0];
        let clip: Vec<f32> = clip.iter().copied().cycle().take(900).collect();
        let packed = pack(&audio, key, &[&clip]);
        assert_eq!(packed.wave[0], f16::from_f32(0.5).to_bits());
        assert_eq!(packed.wave[1], f16::from_f32(-0.25).to_bits());
    }

    #[test]
    fn a_short_pass_pads_the_missing_clips_with_empty_items() {
        let audio = base();
        let key = PassKey {
            class: 4,
            bucket: 16_000,
        };
        let clip = vec![0.1f32; 800];
        let packed = pack(&audio, key, &[&clip]);
        assert_eq!(packed.frames.len(), 4);
        assert_eq!(&packed.frames[1..], &[0, 0, 0]);
        assert_eq!(&packed.conv_frames[1..], &[0, 0, 0]);
    }

    #[test]
    fn the_product_rows_cover_every_layer_of_every_shape() {
        let audio = base();
        let b = rate_buckets();
        let rows = product_rows(&audio, &b);
        // 20 s, one clip: 63,999 rows at conv0 and 999 at the end; 16 clips of 1 s: 16 x 49
        assert!(rows.contains(&63_999));
        assert!(rows.contains(&999));
        assert!(rows.contains(&(16 * audio.frames(16_000))));
        assert!(rows.windows(2).all(|w| w[0] < w[1]));
    }
}
