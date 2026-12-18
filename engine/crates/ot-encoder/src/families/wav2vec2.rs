//! wav2vec2 sequence classification and CTC on the device: the `nn` kernels, the reused Whisper
//! areas and cuBLASLt products (the CTC head is in the word aligner).
//!
//! Clips are batched. [`plan`] puts each clip of a call in the smallest length bucket that holds
//! it and cuts a bucket's clips into passes of 1, 2, 4, 8 or 16; a pass runs its clips together,
//! padded to the bucket with every stage over `clips · frames` rows (the private `pass` module has the stages and
//! the argument that the padding changes no clip). Each pass shape is recorded once as a CUDA
//! graph (the private `graphs` module), so a call costs one launch per pass, not one per kernel per clip. A clip's
//! output is the same in any batch and any bucket, byte for byte: every product runs the one
//! algorithm of its key at any row count, and the kernels that see a whole item take each
//! clip's own length.
//!
//! The clips are normalised on the host (`f64` statistics) before they are padded. Scratch is
//! sized once for the largest pass (`plan::PASS_SAMPLES` samples, about 0.46 GB for the 20 s
//! model), and a mutex serialises passes, as the backend trait requires (`Send + Sync`, one
//! stream).

#[expect(
    unsafe_code,
    reason = "the pass graphs' capture; its SAFETY note states the buffer contract"
)]
mod graphs;
mod pass;
pub mod plan;

use std::collections::HashMap;
use std::sync::Mutex;

use cudakit::cudarc::driver::{CudaSlice, CudaView, CudaViewMut};
use cudakit::{Graph, Library, Matmul, Operands, Output as MatmulOutput};
use half::f16;
use ot_nn::kernels::NnRuntime;
use ot_nn::kernels::attn::LenFlashAttention;
use ot_nn::kernels::conv::ConvKernels;
use ot_nn::kernels::pool::PoolKernels;
use ot_whisper::cuda::invariant::InvariantPlans;
use ot_whisper::cuda::rows::{RowSets, Site};
use ot_whisper::kernels::enc::{EncoderGlue, Gelu, Norm};

use self::plan::PassKey;
use crate::audio::{AudioBatch, AudioDims};
use crate::backend::{AudioBackend, Output};
use crate::device::addmm_f16;
use crate::error::EncoderError;
use crate::graph::GraphSlots;
use crate::head::{Activation, Head};
use crate::heads::classify;
use crate::layout::{self, w2v};
use crate::manifest::Manifest;
use crate::reference::ops::linear as host_linear;
use crate::weights::TensorSource;

/// Warps per block of the length-masked attention, as the text encoders.
const ATTN_WARPS: usize = 4;

/// Columns of an FP16 product operand that keep its rows on a 16-byte boundary.
const ALIGN_HALVES: usize = 8;

/// The first convolution's kernel width after padding with zero taps.
#[must_use]
pub fn padded_kernel(k: usize) -> usize {
    k.div_ceil(ALIGN_HALVES) * ALIGN_HALVES
}

/// A `[out, k]` single-channel convolution weight with zero taps appended to `[out, k_pad]`.
#[must_use]
pub(crate) fn pad_taps(w: &[f32], k: usize, k_pad: usize) -> Vec<f32> {
    w.chunks_exact(k.max(1))
        .flat_map(|row| {
            row.iter()
                .copied()
                .chain(std::iter::repeat_n(0.0, k_pad - k))
        })
        .collect()
}

/// Element counts of the scratch for one clip of `samples`: `[wave, wide, mid, x]` (`a` and `b`
/// are `mid` each, `p` and `q` are `x` each).
#[must_use]
pub fn scratch_lens(manifest: &Manifest, audio: &AudioDims, samples: usize) -> [usize; 4] {
    let d = manifest.dims.hidden_size;
    let (mut frames, mut c_in) = (samples, 1);
    let (mut wide, mut conv_out) = (0usize, 0usize);
    for (i, c) in audio.conv.iter().enumerate() {
        let k = if i == 0 {
            padded_kernel(c.kernel)
        } else {
            c.kernel
        };
        frames = if frames < c.kernel {
            0
        } else {
            (frames - c.kernel) / c.stride + 1
        };
        wide = wide.max(frames * k * c_in);
        conv_out = conv_out.max(frames * c.channels);
        c_in = c.channels;
    }
    let ffn = manifest.dims.intermediate_size;
    let head_width = match &manifest.head {
        Head::MeanClassify { proj, .. } => *proj,
        Head::Ctc { vocab, .. } => vocab.len(),
        _ => 0,
    };
    let wide = wide.max(frames * 3 * d).max(frames * ffn);
    let mid = conv_out.max(frames * d).max(frames * head_width);
    let wave = samples + padded_kernel(audio.conv.first().map_or(0, |c| c.kernel));
    [wave, wide, mid, frames * d]
}

/// Element counts of the scratch of the largest pass of a model with these `buckets`:
/// [`scratch_lens`] of each bucket times each class that fits, the largest of each buffer.
#[must_use]
pub(crate) fn pass_scratch(
    manifest: &Manifest,
    audio: &AudioDims,
    buckets: &[usize],
) -> [usize; 4] {
    plan::keys(buckets).into_iter().fold([0; 4], |most, key| {
        let one = scratch_lens(manifest, audio, key.bucket);
        std::array::from_fn(|i| most[i].max(key.class * one[i]))
    })
}

/// The buckets of `manifest`'s audio model.
fn buckets_of(manifest: &Manifest, audio: &AudioDims) -> Vec<usize> {
    plan::buckets(audio.sampling_rate as usize, manifest.max_seq_length)
}

/// Device bytes [`DeviceWav2vec2::new`] allocates for `manifest`: every weight in FP16 (the first
/// convolution at [`padded_kernel`] taps) and the scratch of the largest pass (`pass_scratch`). What
/// the driver and libraries add (the context, the kernel modules, cuBLASLt's workspace) is not
/// in it: it is the part the model's own shapes decide.
///
/// # Errors
///
/// [`EncoderError::Shape`] for a manifest that is not an audio model.
pub fn device_bytes(manifest: &Manifest) -> Result<u64, EncoderError> {
    let audio = manifest
        .audio
        .as_ref()
        .ok_or_else(|| EncoderError::Shape("not an audio model".into()))?;
    let first = w2v::conv_w(0);
    let weights: usize = layout::manifest_shapes(manifest)
        .iter()
        .map(|(name, shape)| match (name == &first, audio.conv.first()) {
            (true, Some(c)) => shape[0] * padded_kernel(c.kernel),
            _ => shape.iter().product(),
        })
        .sum();
    let [wave, wide, mid, x] = pass_scratch(manifest, audio, &buckets_of(manifest, audio));
    let halves = [wave, wide, mid, mid, x, x]
        .map(|n| n.max(1))
        .iter()
        .sum::<usize>();
    let proj = match &manifest.head {
        Head::MeanClassify { proj, .. } => *proj,
        _ => 0,
    };
    let top = plan::CLASSES[plan::CLASSES.len() - 1];
    let bytes = 2 * (weights + halves) + 2 * 4 * top + 4 * (top * proj).max(1);
    Ok(bytes as u64)
}

/// What the driver's libraries add to a loaded model's [`device_bytes`]: cuBLASLt's workspace and
/// handle, the kernel modules, the graph memory. Measured on the RTX 3080 Ti on 2026-12-13
/// (`benchmark/results/v080/perf-ab/probe-B`): the aligner's `device_bytes` leased 625 MiB and the
/// process grew by 664 MiB around its load, so 39 MiB is not in the shapes; 64 MiB is that plus a
/// margin of about 60 percent of it.
pub const LIBRARY_BYTES: u64 = 64 << 20;

/// What a model leases from the card's ledger: [`device_bytes`] and [`LIBRARY_BYTES`]. The CUDA
/// context is not in it: the engine opens it once for the process and reports it on its own
/// (`context_mib` at start), shared by every model.
///
/// # Errors
///
/// [`EncoderError::Shape`] for a manifest that is not an audio model.
pub fn leased_bytes(manifest: &Manifest) -> Result<u64, EncoderError> {
    device_bytes(manifest).map(|bytes| bytes + LIBRARY_BYTES)
}

/// The scratch of every pass, allocated once for the largest.
#[derive(Debug)]
struct Scratch {
    wave: CudaSlice<u16>,
    wide: CudaSlice<u16>,
    a: CudaSlice<u16>,
    b: CudaSlice<u16>,
    p: CudaSlice<u16>,
    q: CudaSlice<u16>,
    /// Valid frames of each clip after the first convolution (the group norm's lengths).
    conv_lens: CudaSlice<u32>,
    /// Valid frames of each clip after the feature encoder.
    lens: CudaSlice<u32>,
    pooled: CudaSlice<f32>,
}

/// What one pass at a time uses: the scratch and the graphs recorded against it. The graphs are
/// declared first so they drop before the buffers they reference.
#[derive(Debug)]
struct State {
    graphs: GraphSlots<Graph>,
    scratch: Scratch,
}

/// The loaded kernels.
#[derive(Debug)]
struct Kernels {
    glue: EncoderGlue,
    gelu: Gelu,
    attn: LenFlashAttention,
    conv: ConvKernels,
    pool: PoolKernels,
}

/// What runs after the encoder.
#[derive(Debug)]
enum DeviceHead {
    /// The projector and the mean on the device, the classifier on the host.
    Classify {
        labels: Vec<String>,
        activation: Activation,
        proj: usize,
        classifier: (Vec<f32>, Vec<f32>),
    },
    /// `lm_head` over every frame on the device.
    Ctc { vocab: usize },
}

/// A wav2vec2 classifier or CTC model on one GPU.
#[derive(Debug)]
pub struct DeviceWav2vec2 {
    // Declared first, so the graphs and the scratch drop before everything they reference.
    state: Mutex<State>,
    manifest: Manifest,
    audio: AudioDims,
    head: DeviceHead,
    buckets: Vec<usize>,
    weights: HashMap<String, CudaSlice<u16>>,
    plans: InvariantPlans,
    kernels: Kernels,
    // declared last so the buffers above drop before the context
    runtime: NnRuntime,
}

fn device(e: impl std::fmt::Display) -> EncoderError {
    EncoderError::Device(e.to_string())
}

impl DeviceWav2vec2 {
    /// Opens visible device `ordinal` (`CUDA_VISIBLE_DEVICES` decides which host card) and
    /// loads `src` on it, as [`Self::new`].
    ///
    /// # Errors
    ///
    /// [`EncoderError::Device`] when the device cannot be opened, then [`Self::new`]'s.
    pub fn open(ordinal: usize, src: &dyn TensorSource) -> Result<Self, EncoderError> {
        let runtime = NnRuntime::open(ordinal, cudakit::Options::default()).map_err(device)?;
        Self::new(runtime, src)
    }

    /// Uploads `src` as FP16 to `runtime`'s device, loads the kernels, prepares cuBLASLt and
    /// allocates the scratch of the largest pass.
    ///
    /// # Errors
    ///
    /// [`EncoderError::Weights`] for a model that is not a wav2vec2 classifier or CTC model, or a
    /// tensor that cannot be read; [`EncoderError::Shape`] for heads that are not 64 wide;
    /// [`EncoderError::Device`] when an area is not built for this device (the fused attention
    /// needs sm_80) or the driver fails.
    pub fn new(runtime: NnRuntime, src: &dyn TensorSource) -> Result<Self, EncoderError> {
        let manifest = src.manifest().clone();
        let audio = manifest
            .audio
            .clone()
            .ok_or_else(|| EncoderError::Shape("not an audio model".into()))?;
        let dims = &manifest.dims;
        if dims.num_heads == 0 || dims.hidden_size / dims.num_heads != pass::HEAD_DIM {
            return Err(EncoderError::Shape(format!(
                "attention heads of {} (width {} in {} heads), the kernel takes {}",
                dims.hidden_size.checked_div(dims.num_heads).unwrap_or(0),
                dims.hidden_size,
                dims.num_heads,
                pass::HEAD_DIM
            )));
        }
        let head = match manifest.head.clone() {
            Head::MeanClassify {
                proj,
                labels,
                activation,
            } => DeviceHead::Classify {
                labels,
                activation,
                proj,
                classifier: (
                    src.tensor_f32(layout::HEAD_CLS_W)?,
                    src.tensor_f32(layout::HEAD_CLS_B)?,
                ),
            },
            Head::Ctc { vocab, .. } => DeviceHead::Ctc { vocab: vocab.len() },
            _ => return Err(EncoderError::Shape("not a wav2vec2 model".into())),
        };
        let proj = match &head {
            DeviceHead::Classify { proj, .. } => *proj,
            DeviceHead::Ctc { .. } => 0,
        };
        runtime.gpu().prepare(Library::CublasLt).map_err(device)?;
        let stream = runtime.gpu().stream().clone();
        let mut weights = HashMap::new();
        for (name, _) in layout::manifest_shapes(&manifest) {
            let mut values = src.tensor_f32(&name)?;
            if name == w2v::conv_w(0) {
                let k = audio.conv.first().map_or(1, |c| c.kernel);
                values = pad_taps(&values, k, padded_kernel(k));
            }
            let bits: Vec<u16> = values.iter().map(|v| f16::from_f32(*v).to_bits()).collect();
            weights.insert(name, stream.clone_htod(&bits).map_err(device)?);
        }
        let kernels = Kernels {
            glue: EncoderGlue::load(&runtime).map_err(device)?,
            gelu: Gelu::load(&runtime).map_err(device)?,
            attn: LenFlashAttention::load(&runtime, ATTN_WARPS).map_err(device)?,
            conv: ConvKernels::load(&runtime).map_err(device)?,
            pool: PoolKernels::load(&runtime).map_err(device)?,
        };
        let buckets = buckets_of(&manifest, &audio);
        let [wave, wide, mid, x] = pass_scratch(&manifest, &audio, &buckets);
        let top = plan::CLASSES[plan::CLASSES.len() - 1];
        let alloc = |n: usize| stream.alloc_zeros::<u16>(n.max(1)).map_err(device);
        let scratch = Scratch {
            wave: alloc(wave)?,
            wide: alloc(wide)?,
            a: alloc(mid)?,
            b: alloc(mid)?,
            p: alloc(x)?,
            q: alloc(x)?,
            conv_lens: stream.alloc_zeros::<u32>(top).map_err(device)?,
            lens: stream.alloc_zeros::<u32>(top).map_err(device)?,
            pooled: stream
                .alloc_zeros::<f32>((top * proj).max(1))
                .map_err(device)?,
        };
        stream.synchronize().map_err(device)?;
        // One algorithm per product key, accepted at every row count of every pass shape: a clip's
        // rows are summed in the same order whatever it is batched with.
        let rows = RowSets::single(Site::Encoder, plan::product_rows(&audio, &buckets));
        Ok(Self {
            state: Mutex::new(State {
                graphs: GraphSlots::default(),
                scratch,
            }),
            manifest,
            audio,
            head,
            buckets,
            weights,
            plans: InvariantPlans::new(rows, None, None),
            kernels,
            runtime,
        })
    }

    fn get(&self, name: &str) -> Result<CudaView<'_, u16>, EncoderError> {
        self.weights
            .get(name)
            .map(CudaSlice::as_view)
            .ok_or_else(|| EncoderError::Shape(format!("no tensor `{name}`")))
    }

    /// `y = round(x · wᵀ + b)` over `rows` rows, FP16, the bias written first and accumulated
    /// onto with β = 1 (PyTorch's `addmm`, as `ot_whisper::cuda::gemm`), the algorithm the product
    /// key's, whatever `rows` is.
    fn linear(
        &self,
        rows: usize,
        x: &CudaView<'_, u16>,
        (w, b): (&CudaView<'_, u16>, Option<&CudaView<'_, u16>>),
        y: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), EncoderError> {
        let gpu = self.runtime.gpu();
        let (outputs, inputs) =
            ot_whisper::cuda::gemm::shape(rows, x.len(), w.len(), y.len()).map_err(device)?;
        let spec =
            Matmul::linear(rows, outputs, inputs, Operands::F16).with_output(MatmulOutput::F16);
        let plan = self.plans.plan(gpu, Site::Encoder, spec).map_err(device)?;
        addmm_f16((gpu, &self.kernels.glue), &plan, (x, w, b), y, outputs)
    }

    fn pair(
        &self,
        w: &str,
        b: &str,
    ) -> Result<(CudaView<'_, u16>, CudaView<'_, u16>), EncoderError> {
        Ok((self.get(w)?, self.get(b)?))
    }

    fn norm<'a>(&self, pair: &'a (CudaView<'a, u16>, CudaView<'a, u16>)) -> Norm<'a> {
        Norm {
            w: &pair.0,
            b: &pair.1,
            eps: self.manifest.dims.layer_norm_eps as f32,
        }
    }

    /// The pass of `key` over `clips` (at most `key.class`, in order): what the head gives each,
    /// the pooled projector output `[proj]` of a classifier or the logits of the clip's frames
    /// `[frames][vocab]` of a CTC model.
    fn run_pass(&self, key: PassKey, clips: &[&[f32]]) -> Result<Vec<Vec<f32>>, EncoderError> {
        let packed = plan::pack(&self.audio, key, clips);
        let mut guard = self
            .state
            .lock()
            .map_err(|_| EncoderError::Device("scratch lock poisoned".into()))?;
        let st = &mut *guard;
        self.execute(st, key, &packed)?;
        let stream = self.runtime.gpu().stream();
        let frames = self.audio.frames(key.bucket);
        match &self.head {
            DeviceHead::Classify { proj, .. } => {
                let pooled = stream
                    .clone_dtoh(&st.scratch.pooled.slice(..key.class * proj))
                    .map_err(device)?;
                Ok(pooled
                    .chunks_exact(*proj)
                    .take(clips.len())
                    .map(<[f32]>::to_vec)
                    .collect())
            }
            DeviceHead::Ctc { vocab } => {
                let bits = stream
                    .clone_dtoh(&st.scratch.a.slice(..key.class * frames * vocab))
                    .map_err(device)?;
                Ok(packed
                    .frames
                    .iter()
                    .zip(bits.chunks_exact(frames * vocab))
                    .take(clips.len())
                    .map(|(&valid, item)| {
                        item[..valid as usize * vocab]
                            .iter()
                            .map(|b| f16::from_bits(*b).to_f32())
                            .collect()
                    })
                    .collect())
            }
        }
    }
}

impl AudioBackend for DeviceWav2vec2 {
    fn manifest(&self) -> &Manifest {
        &self.manifest
    }

    fn run(&self, batch: &AudioBatch) -> Result<Output, EncoderError> {
        batch.check(&self.manifest)?;
        let lengths: Vec<usize> = (0..batch.rows()).map(|r| batch.clip(r).len()).collect();
        let passes = plan::passes(&lengths, &self.buckets)
            .ok_or_else(|| EncoderError::Shape("a clip longer than the largest bucket".into()))?;
        let mut per_clip: Vec<Vec<f32>> = vec![Vec::new(); batch.rows()];
        for pass in passes {
            let clips: Vec<&[f32]> = pass.rows.iter().map(|&row| batch.clip(row)).collect();
            for (row, out) in pass.rows.iter().zip(self.run_pass(pass.key, &clips)?) {
                per_clip[*row] = out;
            }
        }
        match &self.head {
            DeviceHead::Classify {
                labels,
                activation,
                proj,
                classifier,
            } => {
                let mut logits = Vec::with_capacity(batch.rows() * labels.len());
                for pooled in &per_clip {
                    logits.extend(host_linear(
                        pooled,
                        *proj,
                        &classifier.0,
                        Some(&classifier.1),
                    ));
                }
                let scores = classify::activate(&logits, labels.len(), *activation);
                Ok(Output::Scores {
                    labels: labels.clone(),
                    logits,
                    scores,
                })
            }
            DeviceHead::Ctc { vocab } => Ok(Output::Frames {
                vocab: *vocab,
                logits: per_clip.concat(),
            }),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::audio::ConvLayer;
    use ot_nn::reference::conv::{Conv1d, im2col1d};

    #[test]
    fn zero_taps_and_zero_samples_leave_the_first_convolution_unchanged() {
        // The device's padded first convolution against the plain one, on the host reference.
        let (k, stride, n, c_out) = (10, 5, 437, 3);
        let x: Vec<f32> = (0..n).map(|i| (i as f32 * 0.37).sin()).collect();
        let w: Vec<f32> = (0..c_out * k).map(|i| (i as f32 * 0.11).cos()).collect();
        let plain = Conv1d {
            batch: 1,
            c_in: 1,
            frames_in: n,
            k,
            stride,
            pad: 0,
        };
        let want = host_linear(&im2col1d(&x, plain), k, &w, None);
        let kp = padded_kernel(k);
        assert_eq!(kp, 16);
        let mut xp = x.clone();
        xp.resize(n + kp - k, 0.0);
        let padded = Conv1d {
            frames_in: xp.len(),
            k: kp,
            ..plain
        };
        assert_eq!(padded.frames_out(), plain.frames_out());
        let got = host_linear(&im2col1d(&xp, padded), kp, &pad_taps(&w, k, kp), None);
        assert_eq!(got, want);
    }

    fn base_manifest(audio: AudioDims) -> Manifest {
        use crate::config::{Dims, Family};
        use crate::manifest::{MANIFEST_FORMAT, Source, WeightDtype};
        Manifest {
            format: MANIFEST_FORMAT.into(),
            family: Family::Wav2vec2,
            dims: Dims {
                hidden_size: 768,
                num_layers: 12,
                num_heads: 12,
                intermediate_size: 3072,
                vocab_size: 0,
                max_position_embeddings: 0,
                type_vocab_size: 0,
                layer_norm_eps: 1e-5,
                pad_token_id: 0,
            },
            head: Head::MeanClassify {
                proj: 256,
                labels: vec!["female".into(), "male".into()],
                activation: Activation::Softmax,
            },
            max_seq_length: 320_000,
            audio: Some(audio),
            relative: None,
            source: Source {
                repository: "r".into(),
                revision: "v".into(),
                license: "Apache-2.0".into(),
            },
            dtype: WeightDtype::F16,
            tensors: std::collections::BTreeMap::new(),
        }
    }

    #[test]
    fn twenty_seconds_of_scratch_is_about_a_fifth_of_a_gigabyte() {
        let layer = |channels, kernel, stride| ConvLayer {
            channels,
            kernel,
            stride,
        };
        let audio = AudioDims {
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
        };
        let manifest = base_manifest(audio.clone());
        let [wave, wide, mid, x] = scratch_lens(&manifest, &audio, 320_000);
        assert_eq!(x, 999 * 768);
        // conv1's operand (31,999 frames of 3 x 512) is the widest; conv0's output the largest
        assert_eq!(wide, 31_999 * 1536);
        assert_eq!(mid, 63_999 * 512);
        let bytes = 2 * (wave + wide + 2 * mid + 2 * x);
        assert!((150e6..250e6).contains(&(bytes as f64)), "{bytes}");
    }

    #[test]
    fn the_largest_pass_holds_two_clips_of_the_longest_bucket() {
        let layer = |channels, kernel, stride| ConvLayer {
            channels,
            kernel,
            stride,
        };
        let audio = AudioDims {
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
        };
        let manifest = base_manifest(audio.clone());
        let buckets = buckets_of(&manifest, &audio);
        let [wave, wide, mid, x] = pass_scratch(&manifest, &audio, &buckets);
        let one = scratch_lens(&manifest, &audio, 320_000);
        // two 20 s clips are the budget, and no other shape needs more of any buffer
        assert_eq!([wave, wide, mid, x], one.map(|n| 2 * n));
        // 16 clips of 1 s, 8 of 4 s: smaller than two of 20 s in every buffer
        let eight = scratch_lens(&manifest, &audio, 64_000);
        assert!(8 * eight[1] < wide && 8 * eight[2] < mid);
        let bytes = device_bytes(&manifest).unwrap_or(0);
        assert!((600e6..800e6).contains(&(bytes as f64)), "{bytes}");
    }
}
